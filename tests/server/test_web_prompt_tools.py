"""The web chat page's starter goals and saved prompts: the script is served publicly and the page wires it in."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.api.routes import home as home_routes


@pytest.fixture(scope="module")
def client() -> TestClient:
    app = FastAPI()
    app.include_router(home_routes.router)
    return TestClient(app)


def test_the_script_is_served_and_public(client: TestClient) -> None:
    response = client.get("/prompt-tools.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/javascript")
    assert "PAIPromptTools" in response.text
    assert "/prompt-tools.js" in _PUBLIC_PATHS, "the page loads it before any token is sent"


def test_the_chat_page_loads_it_and_has_the_saved_prompt_controls(client: TestClient) -> None:
    page = client.get("/chat").text
    for marker in (
        '<script src="/prompt-tools.js"></script>',
        'id="savebtn"',
        'ex.id = "extras"',
        "/saved-prompts",
        "Try asking",
        "Saved prompts",
    ):
        assert marker in page, marker
    # the prompt is only ever put into the input; nothing sends it or uses a browser dialog
    assert "useText(g.text)" in page and "send(g.text)" not in page
    for popup in ("alert(", "confirm(", "prompt("):
        assert popup not in page, popup
