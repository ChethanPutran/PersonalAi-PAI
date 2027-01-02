"""Public landing page served at ``/`` (the future PAI website)."""

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from pai.api.security_headers import user_page_response
from pai.api.user_pages import SitePage, render_user_page

router = APIRouter()

_PAGE = Path(__file__).resolve().parent.parent / "user" / "home.html"
_DOCS_LINK = '<a href="/docs">API</a>'


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def home_page(request: Request) -> HTMLResponse:
    """Static landing page. No user data; ``/`` is already in the auth middleware's public paths."""
    if not _PAGE.is_file():
        return HTMLResponse("<h1>PAI</h1><p>Home page not installed.</p>", status_code=500)
    page = render_user_page(request.app, _PAGE, SitePage.HOME)
    if request.app.docs_url is None:  # api.docs off (production): no link to a page that answers 404
        page = page.replace(_DOCS_LINK, "", 1)
    return user_page_response(request, page, cache_control="no-cache")


_CHAT_PAGE = _PAGE.with_name("chat.html")
_WEB_DEVICE_JS = _PAGE.with_name("web-device.js")
_CODE_STEP_JS = _PAGE.with_name("code-step.js")
_VOICE_PREFS_JS = _PAGE.with_name("voice-prefs.js")
_APPROVAL_DIALOG_JS = _PAGE.with_name("approval-dialog.js")
_VOICE_CAPTIONS_JS = _PAGE.with_name("voice-captions.js")
_REPLY_RECOVERY_JS = _PAGE.with_name("reply-recovery.js")
_MESSAGE_ACTIONS_JS = _PAGE.with_name("message-actions.js")
_SITE_HEADER_JS = _PAGE.with_name("site-header.js")
_PROMPT_TOOLS_JS = _PAGE.with_name("prompt-tools.js")
_INTEGRATIONS_JS = _PAGE.with_name("integrations-settings.js")
_TODO_JS = _PAGE.with_name("todo-settings.js")
_SUGGESTIONS_JS = _PAGE.with_name("suggestions.js")
_LEARNED_JS = _PAGE.with_name("learned.js")
_SKILLS_JS = _PAGE.with_name("skills-settings.js")
_SKILL_RUN_JS = _PAGE.with_name("skill-run.js")
_MIC_WORKLET_JS = _PAGE.with_name("mic-worklet.js")


@router.get("/chat", response_class=HTMLResponse, include_in_schema=False)
async def chat_page(request: Request) -> HTMLResponse:
    """The web chat shell. No data in it: every API call it makes needs the user's bearer token."""
    if not _CHAT_PAGE.is_file():
        return HTMLResponse("<h1>Chat page not installed</h1>", status_code=500)
    page = render_user_page(request.app, _CHAT_PAGE, SitePage.CHAT, signed_in=True)
    return user_page_response(request, page, cache_control="no-cache")


_RESET_PAGE = _PAGE.with_name("reset.html")


@router.get("/reset-password", response_class=HTMLResponse, include_in_schema=False)
async def reset_password_page(request: Request) -> HTMLResponse:
    """Public "Reset your password" page for an admin-issued code; it posts to ``/api/v1/auth/reset-password``."""
    if not _RESET_PAGE.is_file():
        return HTMLResponse("<h1>Reset page not installed</h1>", status_code=500)
    page = render_user_page(request.app, _RESET_PAGE)
    return user_page_response(request, page, cache_control="no-cache")


@router.get("/web-device.js", include_in_schema=False)
async def web_device_script() -> Response:
    """Registers the signed-in browser as a 'Web' device and keeps it online. Static, public."""
    if not _WEB_DEVICE_JS.is_file():
        return Response("/* not installed */", media_type="application/javascript", status_code=500)
    return Response(
        _WEB_DEVICE_JS.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/code-step.js", include_in_schema=False)
async def code_step_script() -> Response:
    """The code step of a two-step sign-in, shared by the home, sign-in and Settings pages. Static, public."""
    if not _CODE_STEP_JS.is_file():
        return Response("/* not installed */", media_type="application/javascript", status_code=500)
    return Response(
        _CODE_STEP_JS.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/voice-prefs.js", include_in_schema=False)
async def voice_prefs_script() -> Response:
    """The browser-side voice choices (mic sensitivity, pause length). Static, public."""
    if not _VOICE_PREFS_JS.is_file():
        return Response("/* not installed */", media_type="application/javascript", status_code=500)
    return Response(
        _VOICE_PREFS_JS.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/voice-captions.js", include_in_schema=False)
async def voice_captions_script() -> Response:
    """The web voice call's live captions (both sides, as they are said). Static, public."""
    if not _VOICE_CAPTIONS_JS.is_file():
        return Response("/* not installed */", media_type="application/javascript", status_code=500)
    return Response(
        _VOICE_CAPTIONS_JS.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/message-actions.js", include_in_schema=False)
async def message_actions_script() -> Response:
    """The Copy and Edit buttons under a web chat message (ISS-0499). Static, public."""
    if not _MESSAGE_ACTIONS_JS.is_file():
        return Response("/* not installed */", media_type="application/javascript", status_code=500)
    return Response(
        _MESSAGE_ACTIONS_JS.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/reply-recovery.js", include_in_schema=False)
async def reply_recovery_script() -> Response:
    """Finishes a web chat whose reply stream went dead, from the saved chat (ISS-0496). Static, public."""
    if not _REPLY_RECOVERY_JS.is_file():
        return Response("/* not installed */", media_type="application/javascript", status_code=500)
    return Response(
        _REPLY_RECOVERY_JS.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/prompt-tools.js", include_in_schema=False)
async def prompt_tools_script() -> Response:
    """Starter goals and fill-in blanks for the chat page. Static, public."""
    if not _PROMPT_TOOLS_JS.is_file():
        return Response("/* not installed */", media_type="application/javascript", status_code=500)
    return Response(
        _PROMPT_TOOLS_JS.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/integrations-settings.js", include_in_schema=False)
async def integrations_settings_script() -> Response:
    """The Integrations section of the web Settings page. Static, public."""
    return _script(_INTEGRATIONS_JS)


@router.get("/todo-settings.js", include_in_schema=False)
async def todo_settings_script() -> Response:
    """The To-do section of the web Settings page. Static, public."""
    return _script(_TODO_JS)


@router.get("/learned.js", include_in_schema=False)
async def learned_script() -> Response:
    """What PAI has learned, for the Settings page."""
    return _script(_LEARNED_JS)


@router.get("/suggestions.js", include_in_schema=False)
async def suggestions_script() -> Response:
    """What PAI noticed and offers to do, used by the chat and Settings pages."""
    return _script(_SUGGESTIONS_JS)


@router.get("/skills-settings.js", include_in_schema=False)
async def skills_settings_script() -> Response:
    """The Skills section of the web Settings page. Static, public."""
    return _script(_SKILLS_JS)


@router.get("/skill-run.js", include_in_schema=False)
async def skill_run_script() -> Response:
    """The live checklist of a skill in the web chat. Static, public."""
    return _script(_SKILL_RUN_JS)


@router.get("/mic-worklet.js", include_in_schema=False)
async def mic_worklet_script() -> Response:
    """The web voice call's microphone worklet (an AudioWorklet module). Static, public."""
    return _script(_MIC_WORKLET_JS)


def _script(file: Path) -> Response:
    """A script of the web pages, always revalidated so a new release is used at once."""
    if not file.is_file():
        return Response("/* not installed */", media_type="application/javascript", status_code=500)
    return Response(
        file.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/site-header.js", include_in_schema=False)
async def site_header_script() -> Response:
    """The site header's account menu, shared by every user web page. Static, public."""
    if not _SITE_HEADER_JS.is_file():
        return Response("/* not installed */", media_type="application/javascript", status_code=500)
    return Response(
        _SITE_HEADER_JS.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/approval-dialog.js", include_in_schema=False)
async def approval_dialog_script() -> Response:
    """The web chat's own approval / confirm dialogs (no browser pop-ups). Static, public."""
    if not _APPROVAL_DIALOG_JS.is_file():
        return Response("/* not installed */", media_type="application/javascript", status_code=500)
    return Response(
        _APPROVAL_DIALOG_JS.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


_SITE_CSS = _PAGE.with_name("site.css")
# The website shares the app's tokens and fonts with the admin page: served from its assets (one copy, no CDN),
# whitelisted so nothing else under the admin folder is exposed here, and independent of ``admin.enabled``.
_THEME_DIR = _PAGE.parent.parent / "admin" / "static"
_THEME_FILES = {
    "css/tokens.css": "text/css",
    "css/fonts.css": "text/css",
    "fonts/Inter-Variable.ttf": "font/ttf",
    "fonts/JetBrainsMono-Variable.ttf": "font/ttf",
    "fonts/Orbitron-Variable.ttf": "font/ttf",
    "fonts/Rajdhani-Medium.ttf": "font/ttf",
    "fonts/Rajdhani-SemiBold.ttf": "font/ttf",
    "fonts/Rajdhani-Bold.ttf": "font/ttf",
}


@router.get("/site.css", include_in_schema=False)
async def site_css() -> Response:
    """Maps the website pages' colour names onto the app theme tokens. Static, public."""
    if not _SITE_CSS.is_file():
        return Response("/* not installed */", media_type="text/css", status_code=500)
    return Response(_SITE_CSS.read_text(encoding="utf-8"), media_type="text/css", headers={"Cache-Control": "no-cache"})


@router.get("/theme/{asset:path}", include_in_schema=False)
async def theme_asset(asset: str) -> Response:
    """Theme tokens and bundled fonts (``/theme/css/tokens.css``, ``/theme/fonts/Inter-Variable.ttf``...)."""
    media = _THEME_FILES.get(asset)
    path = _THEME_DIR / asset
    if media is None or not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return Response(path.read_bytes(), media_type=media, headers={"Cache-Control": "public, max-age=300"})
