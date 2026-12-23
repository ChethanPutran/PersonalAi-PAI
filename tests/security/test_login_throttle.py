"""Repeated failed logins are slowed down (ISS-0091, ISS-0193): the counter, then the real login route."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.security.login_throttle import LoginThrottle
from pai.server.factory import create_application


def _throttle(**kw: Any) -> tuple[LoginThrottle, list[float]]:
    now = [0.0]
    return LoginThrottle(clock=lambda: now[0], **kw), now


def test_blocks_after_the_limit_and_frees_after_the_window() -> None:
    t, now = _throttle(per_pair=3, per_address=99, window_s=60)
    for _ in range(3):
        assert t.retry_after("1.1.1.1", "a@x.org") == 0
        t.failed("1.1.1.1", "a@x.org")
    assert 0 < t.retry_after("1.1.1.1", "a@x.org") <= 61
    now[0] += 61
    assert t.retry_after("1.1.1.1", "a@x.org") == 0


def test_one_email_being_blocked_does_not_block_another_from_the_same_address() -> None:
    t, _ = _throttle(per_pair=2, per_address=99, window_s=60)
    t.failed("1.1.1.1", "a@x.org")
    t.failed("1.1.1.1", "a@x.org")
    assert t.retry_after("1.1.1.1", "a@x.org") > 0
    assert t.retry_after("1.1.1.1", "b@x.org") == 0
    assert t.retry_after("2.2.2.2", "a@x.org") == 0  # another address is not locked out by it


def test_many_different_emails_from_one_address_hit_the_address_limit() -> None:
    t, _ = _throttle(per_pair=99, per_address=5, window_s=60)
    for i in range(5):
        t.failed("1.1.1.1", f"user{i}@x.org")
    assert t.retry_after("1.1.1.1", "fresh@x.org") > 0


def test_a_success_clears_the_pair_and_the_tracked_keys_are_bounded() -> None:
    t, _ = _throttle(per_pair=2, per_address=99, window_s=60, max_keys=10)
    t.failed("1.1.1.1", "a@x.org")
    t.failed("1.1.1.1", "a@x.org")
    t.succeeded("1.1.1.1", "a@x.org")
    assert t.retry_after("1.1.1.1", "a@x.org") == 0
    for i in range(50):
        t.failed("9.9.9.9", f"u{i}@x.org")
    assert len(t._failures) <= 10


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("throttle")))
    with TestClient(app) as c:
        yield c


def test_the_login_route_answers_429_after_repeated_failures_and_other_accounts_still_work(client: TestClient) -> None:
    for email in ("root@example.com", "carol@example.com"):
        r = client.post("/api/v1/auth/register", json={"email": email, "password": "correct-horse-1"})
        assert r.status_code in (200, 201), r.text
    bad = {"email": "carol@example.com", "password": "wrong-password-1"}
    for _ in range(10):
        assert client.post("/api/v1/auth/login", json=bad).status_code == 401
    blocked = client.post("/api/v1/auth/login", json=bad)
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) > 0
    # the right password is refused too while blocked, and a different account is unaffected
    assert client.post("/api/v1/auth/login", json={**bad, "password": "correct-horse-1"}).status_code == 429
    ok = client.post("/api/v1/auth/login", json={"email": "root@example.com", "password": "correct-horse-1"})
    assert ok.status_code == 200


# ── per-account limit across addresses (ISS-0436) ─────────────────────────────────────────────────────────────────


def test_an_account_is_limited_whatever_address_the_guesser_rotates_through() -> None:
    t, now = _throttle(per_pair=99, per_address=99, window_s=60, per_account=5, account_window_s=600)
    for i in range(5):
        t.failed(f"10.0.0.{i}", "owner@x.org")
    assert t.retry_after("10.9.9.9", "owner@x.org") > 0  # a fresh address is still refused for this account
    assert t.retry_after("10.9.9.9", "other@x.org") == 0  # other accounts are not
    now[0] += 601
    assert t.retry_after("10.9.9.9", "owner@x.org") == 0  # the lock is bounded by the window


def test_an_address_the_owner_signed_in_from_is_not_locked_by_someone_elses_guessing() -> None:
    t, now = _throttle(per_pair=99, per_address=99, window_s=60, per_account=3, account_window_s=600)
    t.succeeded("192.0.2.10", "owner@x.org")  # the owner's usual address
    for i in range(10):
        t.failed(f"198.51.100.{i}", "owner@x.org")  # an attacker rotating addresses
    assert t.retry_after("198.51.100.99", "owner@x.org") > 0
    assert t.retry_after("192.0.2.10", "owner@x.org") == 0
    now[0] += 31 * 24 * 3600  # the exemption expires
    for i in range(3):  # a fresh round of guessing after the exemption expired
        t.failed(f"198.51.100.{i}", "owner@x.org")
    assert t.retry_after("192.0.2.10", "owner@x.org") > 0


def test_a_success_clears_the_account_counter() -> None:
    t, _ = _throttle(per_pair=99, per_address=99, window_s=60, per_account=3, account_window_s=600)
    for i in range(3):
        t.failed(f"10.0.0.{i}", "a@x.org")
    assert t.retry_after("10.0.0.50", "a@x.org") > 0
    t.succeeded("10.0.0.1", "a@x.org")
    assert t.retry_after("10.0.0.50", "a@x.org") == 0
