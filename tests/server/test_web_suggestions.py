"""The web pages load the suggestions script before any token is sent."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.api.routes import home


def test_the_script_is_served_and_both_pages_use_it() -> None:
    app = FastAPI()
    app.include_router(home.router)
    client = TestClient(app)
    script = client.get("/suggestions.js")
    assert script.status_code == 200 and "PAISuggestions" in script.text
    assert "/suggestions.js" in _PUBLIC_PATHS, "the page loads it before any token is sent"
    for name in ("chat.html", "settings.html"):
        assert '<script src="/suggestions.js"></script>' in (home._PAGE.with_name(name)).read_text()
