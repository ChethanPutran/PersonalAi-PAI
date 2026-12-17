"""The admin console carries the configured look (PAI-FE-011 phase 8): ``data-look`` is stamped on the page's
``<html>`` by the server (the ``/admin`` page and the static ``*.html`` pages such as the terminal tab), and the quiet
stylesheet is loaded after the HUD sheets and scoped to that attribute, so the HUD is untouched."""

from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.admin.static_app import ADMIN_STATIC_DIR, AdminStaticFiles
from pai.api.routes.system import admin_panel

QUIET_CSS = ADMIN_STATIC_DIR / "css" / "quiet.css"


def _context(look: str | None) -> Any:
    settings = {"appearance": {"look": look}} if look else {}
    return cast(Any, SimpleNamespace(admin=object(), running_settings=settings))


@pytest.mark.parametrize("look", ["quiet", "hud"])
def test_admin_page_is_served_with_the_look(look: str) -> None:
    response = asyncio.run(admin_panel(context=_context(look)))
    page = bytes(response.body).decode()
    assert re.search(rf'<html[^>]*\sdata-look="{look}"', page)
    assert "Content-Security-Policy" in response.headers


def test_admin_page_without_settings_gets_the_default_look() -> None:
    page = bytes(asyncio.run(admin_panel(context=_context(None))).body).decode()
    assert 'data-look="quiet"' in page


@pytest.mark.parametrize("look", ["quiet", "hud"])
def test_static_admin_pages_are_served_with_the_look(look: str) -> None:
    app = FastAPI()
    app.state.context = SimpleNamespace(running_settings={"appearance": {"look": look}})
    app.mount("/admin/static", AdminStaticFiles(directory=str(ADMIN_STATIC_DIR)), name="admin-static")
    client = TestClient(app)
    response = client.get("/admin/static/terminal.html")
    assert response.status_code == 200
    assert f'data-look="{look}"' in response.text
    assert "unsafe-inline" in response.headers["content-security-policy"]  # the terminal keeps its own CSP
    assert response.headers["cache-control"] == "no-cache"
    css = client.get("/admin/static/css/quiet.css")  # other files are served unchanged
    assert css.status_code == 200 and css.text == QUIET_CSS.read_text(encoding="utf-8")


def test_quiet_sheet_is_loaded_last_and_only_styles_the_quiet_look() -> None:
    index = (ADMIN_STATIC_DIR / "index.html").read_text(encoding="utf-8")
    sheets = re.findall(r'href="/admin/static/css/([\w-]+)\.css"', index)
    # quiet.css comes after every HUD sheet; only the quiet view sheets (quiet_<views>.css) may follow it
    assert all(name.startswith("quiet_") for name in sheets[sheets.index("quiet") + 1 :]), sheets
    css = "\n".join(
        re.sub(r"/\*.*?\*/", "", f.read_text(encoding="utf-8"), flags=re.S)
        for f in [QUIET_CSS, *sorted(QUIET_CSS.parent.glob("quiet_*.css"))]
    )
    selectors = [s.strip() for s in re.findall(r"([^{}@]+)\{", css)]
    for sel in selectors:
        if sel.startswith('html:not([data-look="quiet"])'):
            continue  # the one HUD rule: hide quiet-only markup
        flat = re.sub(r"\((?:[^()]|\([^()]*\))*\)", "()", sel)  # commas inside :is(...) / :not(...) do not split
        for part in flat.split(","):
            if part.strip() and not part.strip().startswith(('html[data-look="quiet"]', "media")):
                pytest.fail(f"quiet.css selector not scoped to the quiet look: {part.strip()!r}")


def test_narrow_width_sheet_is_last_and_only_inside_width_queries() -> None:
    """quiet_narrow.css (ISS-0374) must win over the view sheets, and must not change the quiet look on a wide screen."""
    index = (ADMIN_STATIC_DIR / "index.html").read_text(encoding="utf-8")
    sheets = re.findall(r'href="/admin/static/css/([\w-]+)\.css"', index)
    assert sheets[-1] == "quiet_narrow", sheets
    css = re.sub(r"/\*.*?\*/", "", (QUIET_CSS.parent / "quiet_narrow.css").read_text(encoding="utf-8"), flags=re.S)
    depth, outside = 0, ""
    for ch in css:  # text at brace depth 0 may only be @media (max-width: ...) preludes
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0:
            outside += ch
    preludes = [p.strip() for p in outside.split("\n") if p.strip()]
    assert preludes and all(re.fullmatch(r"@media \(max-width: \d+px\)", p) for p in preludes), preludes
