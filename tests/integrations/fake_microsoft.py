"""A pretend Microsoft: its sign-in, and Graph with the answers each test file gives."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

import httpx2


class FakeMicrosoft:
    """As far as PAI uses it, and what it was sent. A subclass answers for one service."""

    def __init__(self) -> None:
        self.asked: list[httpx2.Request] = []
        self.tokens: list[dict[str, list[str]]] = []
        self.refuse: int | None = None

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        url = request.url
        assert not str(url.host).endswith(".pai.invalid"), "that must never leave the process"
        if url.host == "login.microsoftonline.com":
            return self.sign_in(request)
        assert url.host == "graph.microsoft.com", url
        self.asked.append(request)
        if self.refuse:
            return httpx2.Response(self.refuse, json={"error": {"code": "x", "message": "secret details"}})
        return self.answer(request)

    def sign_in(self, request: httpx2.Request) -> httpx2.Response:
        """As the real one on 2026-12-23: only this one metadata address, no word on PKCE, a placeholder as issuer."""
        tenant, _, rest = request.url.path.strip("/").partition("/")
        if rest == "v2.0/.well-known/openid-configuration":
            base = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0"
            issuer = tenant if tenant != "organizations" else "{tenantid}"
            about: dict[str, Any] = {"issuer": f"https://login.microsoftonline.com/{issuer}/v2.0"}
            about.update(authorization_endpoint=f"{base}/authorize", token_endpoint=f"{base}/token")
            return httpx2.Response(200, json={**about, "response_types_supported": ["code"]})
        if rest == "oauth2/v2.0/token":
            self.tokens.append(parse_qs(request.content.decode()))
            token = {"access_token": "eyJ.token", "token_type": "Bearer", "expires_in": 3600, "refresh_token": "r"}
            return httpx2.Response(200, json={**token, "scope": "Mail.ReadWrite Mail.Send User.Read"})
        return httpx2.Response(404)

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        """What Graph says to one request."""
        raise NotImplementedError

    @property
    def sent(self) -> dict[str, Any]:
        """The body of the last request."""
        return json.loads(self.asked[-1].content)
