"""The app look setting (PAI-FE-011): read from the running settings, served at GET /appearance (public), stamped
into the user web pages, and changed live by a settings reload."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.api.routes import appearance as appearance_routes
from pai.api.routes import home as home_routes
from pai.appearance import current_look, look_of_app, stamp_look
from pai.common.constants import API_PREFIX
from pai.common.enums.appearance import DEFAULT_LOOK, AppLook
from pai.config.models.appearance import AppearanceConfig
from pai.config.reload import LIVE_GROUPS


def _app(settings: dict | None) -> FastAPI:
    app = FastAPI()
    app.include_router(appearance_routes.router, prefix=API_PREFIX)
    app.include_router(home_routes.router)
    if settings is not None:
        app.state.context = SimpleNamespace(running_settings=settings)
    return app


def test_default_look_is_quiet_and_the_setting_accepts_only_known_looks():
    assert AppearanceConfig().look is AppLook.QUIET is DEFAULT_LOOK
    assert AppearanceConfig.model_validate({"look": "hud"}).look is AppLook.HUD
    with pytest.raises(ValueError):
        AppearanceConfig.model_validate({"look": "neon"})


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        (None, AppLook.QUIET),
        ({}, AppLook.QUIET),
        ({"appearance": {"look": "hud"}}, AppLook.HUD),
        ({"appearance": {"look": "quiet"}}, AppLook.QUIET),
        ({"appearance": {"look": "neon"}}, AppLook.QUIET),  # unreadable: the default, never an error
    ],
)
def test_current_look(settings, expected):
    assert current_look(settings) is expected


def test_stamp_look_adds_or_replaces_the_attribute():
    assert stamp_look('<!DOCTYPE html>\n<html lang="en">\n<body>', AppLook.HUD) == (
        '<!DOCTYPE html>\n<html lang="en" data-look="hud">\n<body>'
    )
    again = stamp_look('<html lang="en" data-look="hud">', AppLook.QUIET)
    assert again == '<html lang="en" data-look="quiet">'
    assert stamp_look("<p>no html tag</p>", AppLook.HUD) == "<p>no html tag</p>"


def test_endpoint_is_public_and_returns_the_running_look():
    assert f"{API_PREFIX}/appearance" in _PUBLIC_PATHS
    client = TestClient(_app({"appearance": {"look": "hud"}}))
    assert client.get(f"{API_PREFIX}/appearance").json() == {"look": "hud"}


def test_web_pages_carry_the_look_and_default_without_a_context():
    assert look_of_app(_app(None)) is AppLook.QUIET
    hud = TestClient(_app({"appearance": {"look": "hud"}}))
    for path in ("/", "/chat"):
        assert 'data-look="hud"' in hud.get(path).text
    assert 'data-look="quiet"' in TestClient(_app(None)).get("/").text


def test_appearance_is_a_live_reload_group():
    assert LIVE_GROUPS["appearance"] == ("appearance",)


def test_web_quiet_colours_match_the_app():
    """site.css's quiet look uses the same colours as the app's PaiQuiet tokens (one design, two clients)."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    dart = (root / "frontend/lib/ui/theme/pai_design.dart").read_text(encoding="utf-8")
    css = (root / "src/pai/api/user/site.css").read_text(encoding="utf-8").upper()
    tokens = dict(re.findall(r"static const (\w+) = Color\(0xFF([0-9A-F]{6})\)", dart))
    for name in (
        "canvas",
        "raised",
        "text",
        "textMuted",
        "textFaint",
        "accent",
        "success",
        "warning",
        "danger",
        "lightCanvas",
        "lightText",
        "lightTextMuted",
        "lightAccent",
        "lightDanger",
    ):
        assert f"#{tokens[name]}" in css, f"PaiQuiet.{name} (#{tokens[name]}) missing from site.css"
