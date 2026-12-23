"""API docs off outside development, and a CORS policy that never lets every web site in with credentials."""

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from pai.config.app import Config
from pai.config.models.app import APIConfig, CORSConfig, api_docs_enabled
from pai.server.application import create_app, docs_routes

DOC_PATHS = ("/docs", "/redoc", "/openapi.json")


def _config(environment: str, docs: bool | None = None) -> Config:
    config = Config()
    config.app.environment = environment
    config.api.docs = docs
    return config


@pytest.mark.parametrize(
    ("environment", "docs", "served"),
    [
        ("development", None, True),
        ("Development ", None, True),
        ("production", None, False),
        ("staging", None, False),
        ("production", True, True),
        ("development", False, False),
    ],
)
def test_docs_follow_the_setting_then_the_environment(environment: str, docs: bool | None, served: bool) -> None:
    assert api_docs_enabled(APIConfig(docs=docs), environment) is served
    routes = docs_routes(_config(environment, docs))
    assert (routes["openapi_url"] is not None) is served
    assert (routes["docs_url"] is not None) is served
    assert (routes["redoc_url"] is not None) is served


def _client(config: Config) -> TestClient:
    # No `with`: the lifespan (which would start the real components) never runs.
    return TestClient(create_app(config, MagicMock()))


def test_production_app_does_not_serve_docs_or_schema() -> None:
    client = _client(_config("production"))
    for path in DOC_PATHS:
        assert client.get(path).status_code == 404, path


def test_development_app_serves_docs_and_schema() -> None:
    client = _client(_config("development"))
    for path in DOC_PATHS:
        assert client.get(path).status_code == 200, path


def test_home_page_links_to_docs_only_while_they_exist() -> None:
    link = 'href="/docs"'
    assert link not in _client(_config("production")).get("/").text
    assert link in _client(_config("development")).get("/").text


def test_cors_defaults_allow_no_other_origin() -> None:
    assert CORSConfig().allow_origins == []


def test_cors_wildcard_with_credentials_is_refused() -> None:
    with pytest.raises(ValidationError, match="allow_origins"):
        CORSConfig(allow_origins=["*"], allow_credentials=True)
    CORSConfig(allow_origins=["*"], allow_credentials=False)
    CORSConfig(enabled=False, allow_origins=["*"], allow_credentials=True)


def test_cors_unlisted_origin_gets_no_allow_header() -> None:
    config = _config("production")
    config.api.cors = CORSConfig(allow_origins=["http://localhost:5173"], allow_methods=["GET", "POST"])
    client = _client(config)
    preflight = {"Access-Control-Request-Method": "POST"}
    evil = client.options("/api/v1/auth/login", headers={"Origin": "https://evil.example", **preflight})
    assert "access-control-allow-origin" not in evil.headers
    ok = client.options("/api/v1/auth/login", headers={"Origin": "http://localhost:5173", **preflight})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_cors_disabled_sends_no_cors_headers() -> None:
    config = _config("production")
    config.api.cors = CORSConfig(enabled=False)
    response = _client(config).get("/", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers
