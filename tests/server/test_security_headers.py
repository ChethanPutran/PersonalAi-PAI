"""ISS-0441: browser security headers on every response, a script-hash CSP on the user web pages, and a public health
answer that does not tell the exact version."""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.testclient import TestClient

from pai.api.client_address import parse_trusted_proxies
from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.api.routes import account as account_routes
from pai.api.routes import auth as auth_routes
from pai.api.routes import home as home_routes
from pai.api.routes import system as system_routes
from pai.api.security_headers import (
    DEFAULT_CSP,
    SecurityHeadersMiddleware,
    inline_script_hashes,
    user_page_csp,
)
from pai.common.constants import API_PREFIX
from pai.security.tokens.auth import create_access_token

USER_DIR = Path(__file__).resolve().parents[2] / "src" / "pai" / "api" / "user"

PAGES = [
    "/",
    "/chat",
    "/reset-password",
    f"{API_PREFIX}/auth/login",
    f"{API_PREFIX}/account/help",
    f"{API_PREFIX}/account/settings",
    f"{API_PREFIX}/system/admin/legacy",
]

_INLINE = re.compile(r"<script(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)
_HANDLER_ATTR = re.compile(r"<[a-z][^>]*\son[a-z]+\s*=", re.IGNORECASE)


def _app(*, hsts: int = 31_536_000, trusted: tuple[str, ...] = ()) -> FastAPI:
    app = FastAPI()
    app.state.context = SimpleNamespace(running_settings={"appearance": {"look": "quiet"}}, admin=None)
    app.state.trusted_proxies = parse_trusted_proxies(trusted)
    app.include_router(home_routes.router)
    app.include_router(auth_routes.router, prefix=API_PREFIX)
    app.include_router(account_routes.router, prefix=API_PREFIX)
    app.include_router(system_routes.router, prefix=API_PREFIX)
    app.add_middleware(SecurityHeadersMiddleware, hsts_max_age_seconds=hsts)
    return app


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(_app())


def _sha(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


@pytest.mark.parametrize("path", PAGES)
def test_every_user_page_has_a_script_csp_that_covers_exactly_its_inline_scripts(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.status_code == 200, path
    csp = response.headers["content-security-policy"]
    script_src = next(d for d in csp.split(";") if d.strip().startswith("script-src")).split()[1:]
    # No way to run a script that is not this origin's file or one of the page's own blocks.
    assert "'unsafe-inline'" not in script_src and "'unsafe-eval'" not in script_src
    assert not any(s.startswith(("http", "blob:", "data:", "*")) for s in script_src)
    inline = _INLINE.findall(response.text)
    for block in inline:
        assert _sha(block) in script_src, f"{path}: an inline script has no hash in the CSP"
    assert len(script_src) == 1 + len({_sha(b) for b in inline})
    assert "frame-ancestors 'none'" in csp and "base-uri 'none'" in csp and "object-src 'none'" in csp
    # An inline event handler attribute would be blocked by this CSP: the pages must have none.
    assert not _HANDLER_ATTR.search(response.text), f"{path}: inline on*= handler"
    assert "javascript:" not in response.text
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"


def test_a_changed_inline_script_is_not_allowed() -> None:
    html = "<html><script>good()</script></html>"
    csp = user_page_csp(html, "pai.example.org")
    assert _sha("good()") in csp
    assert _sha("evil()") not in csp
    assert inline_script_hashes('<script src="/x.js"></script><script>a()</script><script>a()</script>') == [
        _sha("a()")
    ]


def test_connect_src_names_the_websocket_origin_but_only_for_a_plain_host() -> None:
    assert "connect-src 'self' wss://pai.example.org ws://pai.example.org;" in user_page_csp("", "pai.example.org")
    assert "connect-src 'self' wss://[::1]:8443 ws://[::1]:8443;" in user_page_csp("", "[::1]:8443")
    # A Host header with anything else in it is not echoed into the policy.
    assert "connect-src 'self';" in user_page_csp("", "evil.org; script-src *")
    assert "connect-src 'self';" in user_page_csp("", None)


def test_the_chat_microphone_worklet_is_a_same_origin_file(client: TestClient) -> None:
    page = client.get("/chat").text
    assert 'addModule("/mic-worklet.js")' in page and "createObjectURL(new Blob([WORKLET]" not in page
    script = client.get("/mic-worklet.js")
    assert script.status_code == 200 and 'registerProcessor("pai-mic"' in script.text
    assert "/mic-worklet.js" in _PUBLIC_PATHS


def test_json_responses_get_the_defaults() -> None:
    response = TestClient(_app()).get(f"{API_PREFIX}/system/health")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "microphone=(self)" in response.headers["permissions-policy"]
    assert response.headers["content-security-policy"] == DEFAULT_CSP


def test_a_route_that_sets_its_own_header_keeps_it() -> None:
    app = FastAPI()
    app.state.trusted_proxies = ()

    @app.get("/own")
    def own() -> PlainTextResponse:
        return PlainTextResponse(
            "x", headers={"Content-Security-Policy": "default-src 'none'", "Referrer-Policy": "same-origin"}
        )

    app.add_middleware(SecurityHeadersMiddleware, hsts_max_age_seconds=0)
    response = TestClient(app).get("/own")
    assert response.headers["content-security-policy"] == "default-src 'none'"
    assert response.headers["referrer-policy"] == "same-origin"
    assert response.headers.get_list("content-security-policy") == ["default-src 'none'"]


def test_hsts_only_over_https_and_forwarded_proto_only_from_a_trusted_proxy() -> None:
    plain = TestClient(_app()).get(f"{API_PREFIX}/system/health")
    assert "strict-transport-security" not in plain.headers
    direct = TestClient(_app(), base_url="https://testserver").get(f"{API_PREFIX}/system/health")
    assert direct.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"
    # TestClient's peer is "testclient" (not an address): a forwarded header from it is not believed.
    spoofed = TestClient(_app()).get(f"{API_PREFIX}/system/health", headers={"X-Forwarded-Proto": "https"})
    assert "strict-transport-security" not in spoofed.headers
    off = TestClient(_app(hsts=0), base_url="https://testserver").get(f"{API_PREFIX}/system/health")
    assert "strict-transport-security" not in off.headers


def test_forwarded_proto_from_a_trusted_proxy_turns_hsts_on() -> None:
    app = _app(trusted=("10.0.0.0/8",))
    trusted = TestClient(app, client=("10.1.2.3", 5000)).get(
        f"{API_PREFIX}/system/health", headers={"X-Forwarded-Proto": "https"}
    )
    assert trusted.headers["strict-transport-security"].startswith("max-age=31536000")
    untrusted = TestClient(app, client=("192.0.2.7", 5000)).get(
        f"{API_PREFIX}/system/health", headers={"X-Forwarded-Proto": "https"}
    )
    assert "strict-transport-security" not in untrusted.headers


def test_public_health_does_not_tell_the_version_but_a_signed_in_caller_gets_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TestClient(_app())
    anonymous = client.get(f"{API_PREFIX}/system/health").json()
    assert anonymous == {"status": "healthy", "system": "Personal AI"}
    bad = client.get(f"{API_PREFIX}/system/health", headers={"Authorization": "Bearer not-a-token"}).json()
    assert "version" not in bad
    token = create_access_token("user-1")
    signed_in = client.get(f"{API_PREFIX}/system/health", headers={"Authorization": f"Bearer {token}"}).json()
    assert signed_in["status"] == "healthy" and signed_in["version"]


def test_json_response_class_is_not_affected_by_the_middleware_beyond_headers() -> None:
    app = FastAPI()
    app.state.trusted_proxies = ()

    @app.get("/j")
    def j() -> JSONResponse:
        return JSONResponse({"a": 1})

    app.add_middleware(SecurityHeadersMiddleware, hsts_max_age_seconds=0)
    response = TestClient(app).get("/j")
    assert response.json() == {"a": 1}
