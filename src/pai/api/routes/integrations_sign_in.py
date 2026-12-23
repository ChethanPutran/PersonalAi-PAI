"""Connecting a service by signing in at it in the browser (PAI-PLG-019 5.5).

The app asks for a link; the rest happens in a browser that does not hold the app's login. The two public pages here
therefore trust only the link's secret and the cookie they set themselves (``pai.integrations.oauth``).
"""

from __future__ import annotations

from http import HTTPStatus
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import Environment
from pydantic import BaseModel

from pai.api.dependencies import get_current_user
from pai.api.routes.integrations import get_integrations, raise_http
from pai.api.user_pages import render_user_page
from pai.app_context import PAIAppContext, get_app_context
from pai.integrations.client import ServiceCallError
from pai.integrations.oauth import SIGN_IN_SECONDS, BrowserSignIn
from pai.integrations.service import NO_PUBLIC_ADDRESS, IntegrationError, IntegrationService
from pai.storage.repositories.user import UserRepository

router = APIRouter(prefix="/integrations", tags=["integrations"])

COOKIE = "pai_connect"
_PAGE = Path(__file__).resolve().parent.parent / "user" / "connect.html"
_TEMPLATES = Environment(autoescape=True)
#: No script, no frame around the button, and no address with a secret handed on to another site.
_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
}

Browser = Annotated[str | None, Cookie(alias=COOKIE)]


class SignInLink(BaseModel):
    """Where the user's browser has to go; good for one browser and one minute."""

    url: str


def _sign_in(context: Annotated[PAIAppContext, Depends(get_app_context)]) -> BrowserSignIn:
    """The running sign-in; 409 ``no_public_address`` while no service could send a browser back to this server."""
    if context.integration_sign_in is None:
        raise HTTPException(409, {"code": "no_public_address", "message": NO_PUBLIC_ADDRESS})
    return context.integration_sign_in


SignIn = Annotated[BrowserSignIn, Depends(_sign_in)]


def _page(request: Request, title: str, *lines: str, status: int = 200, **values: str) -> HTMLResponse:
    template = _TEMPLATES.from_string(render_user_page(request.app, _PAGE))
    html = template.render(title=title, lines=lines, **{"ticket": "", "account": "", "service": "", **values})
    return HTMLResponse(html, status_code=status, headers=_HEADERS)


def _problem(request: Request, error: IntegrationError | ServiceCallError) -> HTMLResponse:
    status = error.status if isinstance(error, IntegrationError) else HTTPStatus.BAD_GATEWAY
    return _page(request, "Not connected", str(error), status=status)


@router.post("/{connector_id}/sign-in", response_model=SignInLink)
async def sign_in_link(
    connector_id: str,
    sign_in: SignIn,
    user_id: Annotated[str, Depends(get_current_user)],
    _: Annotated[IntegrationService, Depends(get_integrations)],
) -> SignInLink:
    """The page to open in a browser to connect a service, or to connect it again."""
    try:
        return SignInLink(url=sign_in.link(user_id, connector_id))
    except IntegrationError as error:
        raise_http(error)


@router.get("/oauth/start", response_class=HTMLResponse, include_in_schema=False)
async def sign_in_page(
    ticket: str,
    request: Request,
    sign_in: SignIn,
    context: Annotated[PAIAppContext, Depends(get_app_context)],
    browser: Browser = None,
) -> HTMLResponse:
    """Names the service and the PAI account it will belong to, with one button."""
    try:
        user_id, spec, cookie = sign_in.open(ticket, browser)
    except IntegrationError as error:
        return _problem(request, error)
    async with context.database.session() as session:
        user = await UserRepository(session).get(user_id)
    page = _page(
        request,
        f"Connect {spec.name}",
        spec.description,
        ticket=ticket,
        service=spec.name,
        account=user.email if user is not None else "",
    )
    # Lax: sent when the service sends the browser back, never with a form another site submits.
    page.set_cookie(
        COOKIE,
        cookie,
        max_age=SIGN_IN_SECONDS,
        path=request.url.path.removesuffix("/start"),
        secure=sign_in.secure,
        httponly=True,
        samesite="lax",
    )
    return page


@router.post("/oauth/start", include_in_schema=False)
async def start_sign_in(
    ticket: Annotated[str, Form()], request: Request, sign_in: SignIn, browser: Browser = None
) -> Response:
    """The button: on to the service's own sign-in page."""
    try:
        url = await sign_in.start(ticket, browser)
    except IntegrationError as error:
        return _problem(request, error)
    return RedirectResponse(url, status_code=HTTPStatus.SEE_OTHER, headers=_HEADERS)


@router.get("/oauth/{issuer_hash}/callback", response_class=HTMLResponse, include_in_schema=False)
async def sign_in_callback(
    issuer_hash: str, request: Request, sign_in: SignIn, browser: Browser = None
) -> HTMLResponse:
    """The service sends the browser back here. ``issuer_hash`` tells the library which sign-in server answered."""
    try:
        spec = await sign_in.finish(f"/integrations/oauth/{issuer_hash}/callback?{request.url.query}", browser)
    except (IntegrationError, ServiceCallError) as error:
        return _problem(request, error)
    return _page(request, f"{spec.name} is connected", "You can close this page and go back to PAI.")
