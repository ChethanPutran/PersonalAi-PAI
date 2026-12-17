"""The ONE site header of the user web pages (PAI-FE-011, ISS-0379): every page that shows it is served with the same
markup from ``user/site-header.html`` in place of its marker, with its own page selected, and its account behaviour
comes from the one shared script."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.api.routes import account as account_routes
from pai.api.routes import home as home_routes
from pai.api.user_pages import SITE_HEADER_MARKER, SitePage, site_header
from pai.common.constants import API_PREFIX

USER_DIR = Path(__file__).resolve().parents[2] / "src" / "pai" / "api" / "user"
PAGES = {
    "/": ("Home", False),
    "/chat": ("Chat", True),
    f"{API_PREFIX}/account/help": ("Help", False),
    f"{API_PREFIX}/account/settings": ("Settings", True),
}


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(home_routes.router)
    app.include_router(account_routes.router, prefix=API_PREFIX)
    app.state.context = SimpleNamespace(running_settings={"appearance": {"look": "quiet"}})
    return TestClient(app)


def _header(page: str) -> str:
    return page.split('<header class="qnav q-only"', 1)[1].split("</header>", 1)[0]


@pytest.mark.parametrize("path", list(PAGES))
def test_every_page_carries_the_same_header_with_its_page_selected(path: str) -> None:
    label, signed_in = PAGES[path]
    page = _client().get(path).text
    assert SITE_HEADER_MARKER not in page
    assert page.count('<header class="qnav q-only"') == 1
    header = _header(page)
    selected = re.findall(r'<a class="on" href="[^"]+" aria-current="page">([^<]+)</a>', header)
    assert selected == [label]
    # Pages that need a sign-in show the account menu at once; public ones show "Sign in" until the script knows.
    assert ('id="qacct" hidden' in header) is not signed_in
    assert ('id="qacct-in" href="/api/v1/auth/login" hidden' in header) is signed_in
    assert '<script src="/site-header.js"></script>' in page


def test_the_header_markup_is_the_same_on_every_page_but_the_selection() -> None:
    client = _client()
    shapes = {re.sub(r' class="on"| aria-current="page"| hidden', "", _header(client.get(p).text)) for p in PAGES}
    assert len(shapes) == 1


def test_pages_no_longer_carry_a_header_of_their_own() -> None:
    for name in ("home.html", "chat.html", "help.html", "settings.html"):
        page = (USER_DIR / name).read_text(encoding="utf-8")
        assert page.count(SITE_HEADER_MARKER) == 1, name
        assert "<header" not in page, name


def test_the_shared_script_is_public_and_served() -> None:
    assert "/site-header.js" in _PUBLIC_PATHS
    response = _client().get("/site-header.js")
    assert response.status_code == 200
    assert "window.PaiSiteHeader" in response.text


def test_no_page_selected_when_none_is_given() -> None:
    assert 'aria-current="page"' not in site_header(None, signed_in=False)
    assert site_header(SitePage.HELP, signed_in=False).count('aria-current="page"') == 1
