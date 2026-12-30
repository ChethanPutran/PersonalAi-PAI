"""The web chat can finish a reply whose connection died: its script is served publicly and used by the page (ISS-0496)."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.api.routes import home

PAGE = Path(home.__file__).parents[1] / "user" / "chat.html"


def test_the_script_is_served_without_a_login_and_loaded_before_the_page_uses_it() -> None:
    app = FastAPI()
    app.include_router(home.router)
    r = TestClient(app).get("/reply-recovery.js")
    assert r.status_code == 200 and "PAIReplyRecovery" in r.text
    assert r.headers["content-type"].startswith("application/javascript")
    assert "/reply-recovery.js" in _PUBLIC_PATHS
    html = PAGE.read_text(encoding="utf-8")
    assert 0 < html.index('<script src="/reply-recovery.js"></script>') < html.index("PAIReplyRecovery.watch(")
