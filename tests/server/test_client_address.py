"""The real client address behind a trusted proxy (ISS-0436): headers only from a trusted peer."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.api.client_address import parse_trusted_proxies, resolve_client_address
from pai.config.models.app import APIConfig
from pai.server.factory import create_application

TUNNEL = parse_trusted_proxies(["172.25.0.0/16"])


def test_untrusted_peer_header_is_ignored() -> None:
    headers = {"cf-connecting-ip": "203.0.113.7", "x-forwarded-for": "203.0.113.8"}
    assert resolve_client_address("198.51.100.4", headers, TUNNEL) == "198.51.100.4"  # spoof attempt


def test_no_trusted_proxies_always_uses_the_peer() -> None:
    assert resolve_client_address("172.25.0.8", {"cf-connecting-ip": "203.0.113.7"}, ()) == "172.25.0.8"


def test_trusted_peer_uses_cf_connecting_ip_then_first_forwarded_hop() -> None:
    both = {"cf-connecting-ip": "203.0.113.7", "x-forwarded-for": "203.0.113.8, 172.25.0.8"}
    assert resolve_client_address("172.25.0.8", both, TUNNEL) == "203.0.113.7"
    xff = {"cf-connecting-ip": "", "x-forwarded-for": "2001:db8::1, 172.25.0.8"}
    assert resolve_client_address("172.25.0.8", xff, TUNNEL) == "2001:db8::1"


def test_trusted_peer_with_a_bad_or_missing_header_falls_back_to_the_peer() -> None:
    assert resolve_client_address("172.25.0.8", {"cf-connecting-ip": "not-an-ip"}, TUNNEL) == "172.25.0.8"
    assert resolve_client_address("172.25.0.8", {}, TUNNEL) == "172.25.0.8"
    assert resolve_client_address(None, {}, TUNNEL) == "unknown"


def test_cidr_and_single_address_matching() -> None:
    nets = parse_trusted_proxies(["10.0.0.5", "fd00::/8"])
    assert resolve_client_address("10.0.0.5", {"cf-connecting-ip": "203.0.113.1"}, nets) == "203.0.113.1"
    assert resolve_client_address("10.0.0.6", {"cf-connecting-ip": "203.0.113.1"}, nets) == "10.0.0.6"
    assert resolve_client_address("fd12::3", {"cf-connecting-ip": "203.0.113.1"}, nets) == "203.0.113.1"


def test_config_refuses_a_bad_entry() -> None:
    with pytest.raises(ValidationError, match="trusted_proxies"):
        APIConfig(trusted_proxies=["172.25.0.0/99"])
    assert APIConfig(trusted_proxies=[" 172.25.0.0/16 "]).trusted_proxies == ["172.25.0.0/16"]


@pytest.fixture
def app(tmp_path: Path):
    """A fresh app per test: a FastAPI app's lifespan is started once."""
    config = isolated_config(tmp_path)
    config.api.trusted_proxies = ["10.10.0.0/16"]
    return create_application(config)


def test_login_throttle_behind_the_tunnel_is_per_real_client(app) -> None:
    """Every request comes from the tunnel's address; one attacker must not lock out everybody."""
    with TestClient(app, client=("10.10.0.8", 5000)) as c:
        r = c.post("/api/v1/auth/register", json={"email": "owner@example.com", "password": "correct-horse-1"})
        assert r.status_code in (200, 201), r.text
        attacker = {"cf-connecting-ip": "203.0.113.66"}
        bad = {"email": "nobody@example.com", "password": "wrong-password-1"}
        for i in range(40):  # the per-address limit, sprayed over many e-mails
            body = {**bad, "email": f"n{i}@example.com"}
            assert c.post("/api/v1/auth/login", json=body, headers=attacker).status_code == 401
        assert c.post("/api/v1/auth/login", json=bad, headers=attacker).status_code == 429
        owner = {"email": "owner@example.com", "password": "correct-horse-1"}
        ok = c.post("/api/v1/auth/login", json=owner, headers={"cf-connecting-ip": "198.51.100.5"})
        assert ok.status_code == 200, ok.text


def test_a_direct_client_cannot_dodge_the_throttle_by_forging_the_header(app) -> None:
    with TestClient(app, client=("198.51.100.200", 5000)) as c:
        for i in range(40):
            body = {"email": f"x{i}@example.com", "password": "wrong-password-1"}
            hdr = {"cf-connecting-ip": f"203.0.113.{i}"}  # a fresh fake address every time
            assert c.post("/api/v1/auth/login", json=body, headers=hdr).status_code == 401
        assert (
            c.post(
                "/api/v1/auth/login",
                json={"email": "y@example.com", "password": "w-1"},
                headers={"cf-connecting-ip": "203.0.113.250"},
            ).status_code
            == 429
        )
