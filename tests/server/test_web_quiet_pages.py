"""The user web pages in the quiet look (PAI-FE-011 phase 7b): the shared site header, the sign-in / sign-up page and
the public "Reset your password" page for an admin-issued code."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.api.routes import auth as auth_routes
from pai.api.routes import home as home_routes
from pai.common.constants import API_PREFIX

USER_DIR = Path(__file__).resolve().parents[2] / "src" / "pai" / "api" / "user"


def _client(look: str | None = None) -> TestClient:
    app = FastAPI()
    app.include_router(home_routes.router)
    app.include_router(auth_routes.router, prefix=API_PREFIX)
    if look is not None:
        app.state.context = SimpleNamespace(running_settings={"appearance": {"look": look}})
    return TestClient(app)


@pytest.mark.parametrize("path", ["/reset-password", f"{API_PREFIX}/auth/login"])
@pytest.mark.parametrize("look", ["quiet", "hud"])
def test_auth_pages_are_served_with_the_look(path: str, look: str) -> None:
    response = _client(look).get(path)
    assert response.status_code == 200
    assert f'data-look="{look}"' in response.text
    assert response.headers["cache-control"] == "no-cache"


def test_reset_page_is_public() -> None:
    assert "/reset-password" in _PUBLIC_PATHS


def test_reset_page_posts_the_code_and_says_what_the_app_says() -> None:
    page = _client().get("/reset-password").text
    assert "<h1>Reset your password</h1>" in page
    assert '"/api/v1/auth/reset-password"' in page
    assert "new_password: pw" in page
    for status, text in (
        (400, "That code is wrong or has expired. Ask your admin for a new one."),
        (429, "Too many tries. Ask your admin for a new code."),
    ):
        assert f"status === {status}" in page and text in page
    assert "status === 422" in page and "Choose a stronger password." in page
    assert "Password changed. Sign in with your new password." in page
    assert 'href="/api/v1/auth/login"' in page


def test_sign_in_page_signs_in_signs_up_and_links_the_reset_page() -> None:
    page = _client().get(f"{API_PREFIX}/auth/login").text
    for needle in (
        "Sign in to PAI",
        "Create your account",
        'href="/reset-password"',
        'href="#register"',
        '"/api/v1/account/profile"',
        "PAIWebDevice.start",
        'location.href = "/chat"',
        '"pai.settings.token"',
    ):
        assert needle in page, needle
    assert "console.log" not in page  # the old page only logged the token


def test_home_links_the_reset_page_and_carries_the_site_header() -> None:
    page = _client().get("/").text
    assert 'href="/reset-password"' in page
    assert '<header class="qnav q-only" aria-label="PAI">' in page
    assert "hud-only" in page  # the HUD navigation stays for the HUD look


def test_chat_page_carries_the_site_header_with_chat_selected() -> None:
    page = _client().get("/chat").text
    assert '<header class="qnav q-only" aria-label="PAI">' in page
    assert '<a class="on" href="/chat" aria-current="page">Chat</a>' in page
    assert 'id="qacct-av"' in page


def test_quiet_only_markup_is_hidden_in_the_hud_look() -> None:
    css = (USER_DIR / "site.css").read_text(encoding="utf-8")
    assert ".q-only { display: none !important; }" in css
    assert ':root[data-look="quiet"] .hud-only { display: none !important; }' in css


TOKEN_PAGES = ("login.html", "home.html", "chat.html", "settings.html", "help.html")


@pytest.mark.parametrize("name", TOKEN_PAGES)
def test_the_sign_in_is_kept_where_every_tab_of_the_browser_sees_it(name):
    """A new tab used to ask for the password again: the token was in sessionStorage, which is per tab."""

    page = (USER_DIR / name).read_text(encoding="utf-8")
    assert not re.search(r"sessionStorage\.setItem\(\s*(TOKEN_KEY|KEY|k)\b", page), "token written per tab"
    reads = re.findall(r"(localStorage|sessionStorage)\.getItem\((?:TOKEN_KEY|KEY|k)\)\s*\|\|", page)
    assert all(first == "localStorage" for first in reads), "a page reads the per-tab copy first"
    if name in ("login.html", "home.html", "settings.html"):  # the pages that sign in
        assert re.search(r"localStorage\.setItem\(\s*(TOKEN_KEY|k)\b", page)


def test_signing_out_in_one_tab_signs_out_the_others():
    script = (USER_DIR / "site-header.js").read_text(encoding="utf-8")
    assert 'window.addEventListener("storage"' in script
    assert "e.key === TOKEN_KEY" in script and "!e.newValue" in script and "location.reload()" in script


def test_the_home_page_sign_in_asks_for_the_two_step_code():
    """The home page's form stored a missing token when two-step verification was on (ISS-0447)."""
    page = (USER_DIR / "home.html").read_text(encoding="utf-8")
    assert "d.two_factor_required" in page and "askCode(d.challenge_token)" in page
    assert "if(!token)throw" in page, "a missing token must never be stored"
    assert "localStorage.setItem(TOKEN_KEY,d.access_token)" not in page
    assert "tok==='undefined'" in page, "a token stored as 'undefined' by the old form is dropped"


@pytest.mark.parametrize(
    ("name", "password_form"), [("home.html", "auth-form"), ("login.html", "auth-form"), ("settings.html", "login-form")]
)
def test_the_code_step_replaces_the_password_form(name, password_form):
    """After a right password only the code is asked for: Settings asked for the password again (ISS-0472)."""
    page = (USER_DIR / name).read_text(encoding="utf-8")
    assert '<script src="/code-step.js"></script>' in page and "PAICodeStep.mount(" in page
    code_form = re.search(r'<form[^>]*id="code-form".*?</form>', page, re.S)
    first_form = re.search(rf'<form[^>]*id="{password_form}".*?</form>', page, re.S)
    assert code_form and first_form
    assert 'type="password"' not in code_form.group(0) and "one-time-code" not in first_form.group(0)
    parts = set(re.findall(r'data-cs="(\w+)"', code_form.group(0)))
    assert parts == {"sub", "label", "input", "submit", "error", "swap", "back"}


def test_the_chat_page_leaves_before_it_is_painted_when_signed_out():
    """Opening /chat signed out showed the chat for a moment, then went to the sign-in card (ISS-0448)."""
    page = (USER_DIR / "chat.html").read_text(encoding="utf-8")
    head = page.split("</head>", 1)[0]
    assert 'location.replace("/#account")' in head, "the signed-out redirect must run in <head>, before the body paints"
    assert "html.auth-check body{visibility:hidden}" in head and 'classList.add("auth-check")' in head
    assert page.count('classList.remove("auth-check")') == 2, "shown once signed in, or when the server is unreachable"


@pytest.mark.parametrize("name", ("home.html", "chat.html", "settings.html", "help.html"))
def test_a_token_stored_as_undefined_is_no_sign_in(name):
    """The old home-page form stored "undefined" as the token (ISS-0447): every page that reads it drops it."""
    page = (USER_DIR / name).read_text(encoding="utf-8")
    assert '"undefined"' in page or "'undefined'" in page


def test_the_sign_in_page_sends_a_signed_in_visitor_to_the_chat():
    """The sign-in page showed the form even with a working sign-in in the browser (ISS-0449)."""
    page = (USER_DIR / "login.html").read_text(encoding="utf-8")
    head = page.split("</head>", 1)[0]
    assert "html.auth-check body{visibility:hidden}" in head and 'classList.add("auth-check")' in head
    assert 'location.replace("/chat")' in page and "signedInAlready" in page
    assert 'if (!token) throw new Error("Something went wrong' in page, "a missing token must never be stored"
