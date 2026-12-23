"""Integrations: connect outside services and choose which of their tools PAI may use (PAI-PLG-019).

Owner only: someone else's connection is 404. A token goes in and never comes out, not even in part.
"""

from __future__ import annotations

from datetime import datetime
from typing import NoReturn

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, SecretStr

from pai.api.dependencies import get_current_user
from pai.app_context import PAIAppContext, get_app_context
from pai.common.enums.integrations import AuthKind, ConnectionStatus, ToolEffect
from pai.integrations.client import CallProblem, ServiceCallError
from pai.integrations.service import IntegrationError, IntegrationService

router = APIRouter(prefix="/integrations", tags=["integrations"])

#: What the user can put right (another token) is their input's fault; the rest is the service's.
_USERS_TO_FIX = frozenset({CallProblem.AUTH, CallProblem.FORBIDDEN})


class ConnectionView(BaseModel):
    """The caller's connection to one service."""

    id: str
    account: str  # as the service names it; empty for a service without accounts
    status: ConnectionStatus
    connected_at: datetime
    tools_on: int
    tools_total: int


class ServiceView(BaseModel):
    """One service PAI knows, and the caller's connection to it."""

    id: str
    name: str
    description: str
    auth: AuthKind
    token_help: str  # how to make the token, for a service that needs one
    connection: ConnectionView | None = None


class ServicesOut(BaseModel):
    """Every service of the catalogue."""

    services: list[ServiceView]


class ToolView(BaseModel):
    """One thing PAI can do at a service."""

    name: str
    description: str
    effect: ToolEffect
    enabled: bool


class ToolsOut(BaseModel):
    """What PAI can do with one connection."""

    tools: list[ToolView]


class ConnectIn(BaseModel):
    """The token the user made at the service; left out for one that needs none."""

    token: SecretStr | None = None


class TokenIn(BaseModel):
    """A new token for a connection."""

    token: SecretStr


class ToolSwitch(BaseModel):
    """Whether PAI may use a tool."""

    enabled: bool


def raise_http(error: IntegrationError | ServiceCallError) -> NoReturn:
    """Answer with the stable code and the text for the user."""
    if isinstance(error, IntegrationError):
        status, code = error.status, error.code
    else:
        status, code = (422 if error.problem in _USERS_TO_FIX else 502), error.problem.value
    raise HTTPException(status, {"code": code, "message": str(error)}) from None


def get_integrations(context: PAIAppContext = Depends(get_app_context)) -> IntegrationService:
    """The running service; 403 ``integrations_disabled`` while the server has integrations switched off."""
    if context.integrations is None:
        message = "Integrations are switched off on this server."
        raise HTTPException(403, {"code": "integrations_disabled", "message": message})
    return context.integrations


async def _services(user_id: str, integrations: IntegrationService) -> dict[str, ServiceView]:
    tools = await integrations.tools(user_id)
    views = {
        spec.id: ServiceView(**spec.model_dump(include={"id", "name", "description", "auth", "token_help"}))
        for spec in integrations.connectors.values()
    }
    for row in await integrations.connections(user_id):
        if row.connector_id not in views:  # its connector file was removed
            continue
        own = [tool for tool in tools if tool.connection_id == row.id]
        views[row.connector_id].connection = ConnectionView(
            id=row.id,
            account=row.account_label,
            status=ConnectionStatus(row.status),
            connected_at=row.created_at,
            tools_on=sum(tool.enabled for tool in own),
            tools_total=len(own),
        )
    return views


@router.get("", response_model=ServicesOut)
async def list_services(
    user_id: str = Depends(get_current_user), integrations: IntegrationService = Depends(get_integrations)
) -> ServicesOut:
    """Every service PAI can connect to, with the caller's connections."""
    return ServicesOut(services=list((await _services(user_id, integrations)).values()))


@router.post("/{connector_id}/connect", response_model=ServiceView, status_code=201)
async def connect(
    connector_id: str,
    body: ConnectIn,
    user_id: str = Depends(get_current_user),
    integrations: IntegrationService = Depends(get_integrations),
) -> ServiceView:
    """Connect a service. The token is tried first and stored (encrypted) only when the service accepts it."""
    token = body.token.get_secret_value() if body.token is not None else None
    try:
        await integrations.connect(user_id, connector_id, token)
    except (IntegrationError, ServiceCallError) as error:
        raise_http(error)
    return (await _services(user_id, integrations))[connector_id]


@router.put("/{connection_id}/token", status_code=204)
async def replace_token(
    connection_id: str,
    body: TokenIn,
    user_id: str = Depends(get_current_user),
    integrations: IntegrationService = Depends(get_integrations),
) -> Response:
    """Give a connection a new token; the old one stays when the service does not accept the new one."""
    try:
        await integrations.replace_token(user_id, connection_id, body.token.get_secret_value())
    except (IntegrationError, ServiceCallError) as error:
        raise_http(error)
    return Response(status_code=204)


@router.get("/{connection_id}/tools", response_model=ToolsOut)
async def list_tools(
    connection_id: str,
    user_id: str = Depends(get_current_user),
    integrations: IntegrationService = Depends(get_integrations),
) -> ToolsOut:
    """What PAI can do with a connection, and what is switched off."""
    try:
        row = await integrations.connection(user_id, connection_id)
    except IntegrationError as error:
        raise_http(error)
    spec = integrations.connectors.get(row.connector_id)
    rules = spec.tools if spec is not None else {}
    return ToolsOut(
        tools=[
            ToolView(name=t.name, description=rules[t.name].description, effect=rules[t.name].effect, enabled=t.enabled)
            for t in await integrations.tools(user_id)
            if t.connection_id == row.id and t.name in rules
        ]
    )


@router.put("/{connection_id}/tools/{tool}", status_code=204)
async def switch_tool(
    connection_id: str,
    tool: str,
    body: ToolSwitch,
    user_id: str = Depends(get_current_user),
    integrations: IntegrationService = Depends(get_integrations),
) -> Response:
    """Allow or stop PAI using one tool."""
    try:
        await integrations.set_tool_enabled(user_id, connection_id, tool, enabled=body.enabled)
    except IntegrationError as error:
        raise_http(error)
    return Response(status_code=204)


@router.delete("/{connection_id}", status_code=204)
async def disconnect(
    connection_id: str,
    user_id: str = Depends(get_current_user),
    integrations: IntegrationService = Depends(get_integrations),
) -> Response:
    """Forget a connection with its token."""
    try:
        await integrations.disconnect(user_id, connection_id)
    except IntegrationError as error:
        raise_http(error)
    return Response(status_code=204)
