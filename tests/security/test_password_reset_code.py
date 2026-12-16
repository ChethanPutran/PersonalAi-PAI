"""Admin-issued password reset codes (PAI-SEC-013): the helpers, then the two routes on the real app."""

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.security.audit.models import AuditEventType
from pai.security.password_reset import (
    CODE_ALPHABET,
    PasswordResets,
    ResetAttempts,
    code_matches,
    generate_code,
    hash_code,
    normalize_code,
)
from pai.server.factory import create_application

# ---- helpers -----------------------------------------------------------------------------------------------------


def test_codes_are_grouped_free_of_look_alikes_and_typed_loosely():
    for _ in range(200):
        code = generate_code()
        assert len(code) == 9 and code[4] == "-"
        assert all(ch in CODE_ALPHABET for ch in code.replace("-", ""))
    assert not set("0O1IL") & set(CODE_ALPHABET)
    stored = hash_code("u1", "ABCD-EFGH")
    assert code_matches("u1", "abcd efgh", stored) and code_matches("u1", "ABCDEFGH", stored)
    assert not code_matches("u2", "ABCD-EFGH", stored)  # the account is part of the hash
    assert not code_matches("u1", "ABCD-EFGJ", stored)
    assert not code_matches("u1", "", None) and not code_matches("u1", "x", "")
    assert normalize_code(" ab-cd\t") == "ABCD"


def test_attempts_lock_after_five_inside_the_window_and_free_after_it():
    now = [0.0]
    attempts = ResetAttempts(clock=lambda: now[0])
    assert [attempts.failed("a@x.io") for _ in range(5)] == [False, False, False, False, True]
    assert attempts.locked("a@x.io") and not attempts.locked("b@x.io")
    now[0] += 15 * 60 + 1
    assert not attempts.locked("a@x.io")
    attempts.failed("a@x.io")
    attempts.succeeded("a@x.io")
    assert not attempts.locked("a@x.io")


def test_issue_uses_the_lifetime():
    resets = PasswordResets(lifetime_minutes=10, wall_clock=lambda: 1000.0)
    code, stored, expires = resets.issue("u1")
    assert expires == 1000 + 600 and code_matches("u1", code, stored)


# ---- the real app ------------------------------------------------------------------------------------------------


def bearer(token):
    return {"Authorization": "Bearer " + token}


def signup(client, email, password="correct-horse-1"):
    r = client.post("/api/v1/auth/register", json={"email": email, "password": password})
    assert r.status_code in (200, 201), r.text
    return r.json()["access_token"], r.json()["user_id"]


def reset(client, email, code, password="brand-new-pass-1"):
    return client.post("/api/v1/auth/reset-password", json={"email": email, "code": code, "new_password": password})


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("reset")))
    with TestClient(app) as client:
        admin_token, _ = signup(client, "root@example.com")  # the first account is the admin
        yield client, app, bearer(admin_token)


def issue(client, admin_h, user_id):
    r = client.post(f"/api/v1/system/users/{user_id}/password-reset-code", headers=admin_h)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_code_resets_the_password_once_and_ends_old_sessions(world):
    client, _app, admin_h = world
    old_token, uid = signup(client, "bob@example.com")
    body = issue(client, admin_h, uid)
    assert set(body) == {"code", "expires_at"} and len(body["code"]) == 9
    time.sleep(1.1)  # tokens carry whole seconds
    assert reset(client, "Bob@Example.com", body["code"].lower()).json() == {"ok": True}
    assert client.get("/api/v1/account/profile", headers=bearer(old_token)).status_code == 401
    login = client.post("/api/v1/auth/login", json={"email": "bob@example.com", "password": "brand-new-pass-1"})
    assert login.status_code == 200
    assert (
        client.post("/api/v1/auth/login", json={"email": "bob@example.com", "password": "correct-horse-1"}).status_code
        == 401
    )
    again = reset(client, "bob@example.com", body["code"], "yet-another-pass-2")  # used once already
    assert again.status_code == 400 and again.json()["detail"] == "invalid_or_expired_code"


def test_wrong_unknown_and_replaced_codes_all_look_the_same(world):
    client, _app, admin_h = world
    _t, uid = signup(client, "carol@example.com")
    first = issue(client, admin_h, uid)["code"]
    second = issue(client, admin_h, uid)["code"]
    answers = [
        reset(client, "carol@example.com", first),  # replaced by the second
        reset(client, "carol@example.com", "AAAA-AAAA"),
        reset(client, "nobody@example.com", second),
    ]
    assert {(r.status_code, r.json()["detail"]) for r in answers} == {(400, "invalid_or_expired_code")}
    assert reset(client, "carol@example.com", second).status_code == 200


def test_an_expired_code_is_refused(world):
    client, app, admin_h = world
    _t, uid = signup(client, "dave@example.com")
    resets = app.state.context.password_resets
    code = issue(client, admin_h, uid)["code"]
    real = resets.wall_clock
    try:
        resets.wall_clock = lambda: real() + 31 * 60
        r = reset(client, "dave@example.com", code)
        assert r.status_code == 400 and r.json()["detail"] == "invalid_or_expired_code"
    finally:
        resets.wall_clock = real


def test_a_weak_password_is_refused_before_the_code_is_spent(world):
    client, _app, admin_h = world
    _t, uid = signup(client, "erin@example.com")
    code = issue(client, admin_h, uid)["code"]
    assert reset(client, "erin@example.com", code, "short").status_code == 422
    assert reset(client, "erin@example.com", code).status_code == 200


def test_five_wrong_tries_lock_the_email_and_void_the_code(world):
    client, _app, admin_h = world
    _t, uid = signup(client, "fred@example.com")
    code = issue(client, admin_h, uid)["code"]
    statuses = [reset(client, "fred@example.com", "ZZZZ-ZZZZ").status_code for _ in range(5)]
    assert statuses == [400, 400, 400, 400, 429]
    locked = reset(client, "fred@example.com", code)
    assert locked.status_code == 429 and locked.json()["detail"] == "too_many_attempts"
    client.app.state.context.password_resets.attempts.succeeded("fred@example.com")  # the window passes
    assert reset(client, "fred@example.com", code).status_code == 400  # the code was voided


def test_only_an_admin_issues_codes_and_the_audit_never_holds_the_code(world):
    client, app, admin_h = world
    user_token, uid = signup(client, "gina@example.com")
    assert client.post(f"/api/v1/system/users/{uid}/password-reset-code", headers=bearer(user_token)).status_code == 403
    assert client.post(f"/api/v1/system/users/{uid}/password-reset-code").status_code == 401
    assert client.post("/api/v1/system/users/missing/password-reset-code", headers=admin_h).status_code == 404
    code = issue(client, admin_h, uid)["code"]
    audit = app.state.context.orchestrator.security_manager.audit_logger
    events = [
        e for e in audit.repository.query(limit=10_000) if e.event_type == AuditEventType.PASSWORD_RESET_CODE_ISSUED
    ]
    assert events and events[-1].metadata["target_user"] == uid
    for e in events:
        text = repr(e)
        assert code not in text and code.replace("-", "") not in text
