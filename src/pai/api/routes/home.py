"""Public landing page served at ``/`` (the future PAI website)."""
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, Response

router = APIRouter()

_PAGE = Path(__file__).resolve().parent.parent / "user" / "home.html"


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def home_page() -> HTMLResponse:
    """Static landing page. No user data; ``/`` is already in the auth middleware's public paths."""
    if not _PAGE.is_file():
        return HTMLResponse("<h1>PAI</h1><p>Home page not installed.</p>", status_code=500)
    return HTMLResponse(_PAGE.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})


_CHAT_PAGE = _PAGE.with_name("chat.html")
_WEB_DEVICE_JS = _PAGE.with_name("web-device.js")


@router.get("/chat", response_class=HTMLResponse, include_in_schema=False)
async def chat_page() -> HTMLResponse:
    """The web chat shell. No data in it: every API call it makes needs the user's bearer token."""
    if not _CHAT_PAGE.is_file():
        return HTMLResponse("<h1>Chat page not installed</h1>", status_code=500)
    return HTMLResponse(_CHAT_PAGE.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})


@router.get("/web-device.js", include_in_schema=False)
async def web_device_script() -> Response:
    """Registers the signed-in browser as a 'Web' device and keeps it online. Static, public."""
    if not _WEB_DEVICE_JS.is_file():
        return Response("/* not installed */", media_type="application/javascript", status_code=500)
    return Response(_WEB_DEVICE_JS.read_text(encoding="utf-8"), media_type="application/javascript",
                    headers={"Cache-Control": "no-cache"})
