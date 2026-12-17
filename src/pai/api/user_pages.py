"""Serve the user web pages (home, chat, help, settings, reset) with the look stamped and the ONE site header filled in.

Every page that shows the site header (brand, Home / Chat / Help / Settings, the account menu) carries the marker
``<!-- pai:site-header -->`` where the header goes; the markup lives once, in ``user/site-header.html``, and its
behaviour once, in ``user/site-header.js`` (PAI-FE-011, design_docs/13_frontend/ui_redesign.md). The pages are static
shells: nothing here reads user data.
"""

from __future__ import annotations

from enum import StrEnum
from html import escape
from pathlib import Path

from pai.appearance import look_of_app, stamp_look

__all__ = ["SITE_HEADER_MARKER", "SitePage", "render_user_page", "site_header"]

USER_DIR = Path(__file__).resolve().parent / "user"
SITE_HEADER_MARKER = "<!-- pai:site-header -->"
_HEADER_FILE = USER_DIR / "site-header.html"


class SitePage(StrEnum):
    """The site header's destinations, in the order the header shows them."""

    HOME = "home"
    CHAT = "chat"
    HELP = "help"
    SETTINGS = "settings"


_LINKS: tuple[tuple[SitePage, str, str], ...] = (
    (SitePage.HOME, "/", "Home"),
    (SitePage.CHAT, "/chat", "Chat"),
    (SitePage.HELP, "/api/v1/account/help", "Help"),
    (SitePage.SETTINGS, "/api/v1/account/settings", "Settings"),
)


def site_header(current: SitePage | None, *, signed_in: bool) -> str:
    """The site header with ``current`` selected. ``signed_in`` picks what shows before the page script knows
    (the account menu on pages that need a sign-in, the "Sign in" link on public ones), so nothing flickers."""
    links = "".join(
        f'<a class="on" href="{href}" aria-current="page">{escape(label)}</a>'
        if page is current
        else f'<a href="{href}">{escape(label)}</a>'
        for page, href, label in _LINKS
    )
    return _HEADER_FILE.read_text(encoding="utf-8").format(
        links=links,
        signin_hidden=" hidden" if signed_in else "",
        account_hidden="" if signed_in else " hidden",
    )


def render_user_page(app: object, page: Path, current: SitePage | None = None, *, signed_in: bool = False) -> str:
    """``page`` with the running look on ``<html>`` and the site header in place of its marker (if it has one)."""
    html = stamp_look(page.read_text(encoding="utf-8"), look_of_app(app))
    if SITE_HEADER_MARKER in html:
        html = html.replace(SITE_HEADER_MARKER, site_header(current, signed_in=signed_in), 1)
    return html
