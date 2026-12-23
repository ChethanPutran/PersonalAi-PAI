"""Two-step verification (PAI-SEC-014): the TOTP helpers, then setup, sign-in, turning off and the admin reset on the
real app."""

import base64
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.security import two_factor as tf
from pai.security.audit.models import AuditEventType
from pai.security.encryption import configure_encryption_key
from pai.security.tokens.auth import decode_access_token
from pai.server.factory import create_application
from pai.storage.models import UserModel

# ---- helpers -----------------------------------------------------------------------------------------------------

RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_totp_matches_the_rfc_6238_sha1_vectors(moment, expected):
    assert tf.totp(RFC_SECRET, moment, digits=8) == expected


def test_hotp_matches_the_rfc_4226_vectors():
    expected = ["755224", "287082", "359152", "969429", "338314", "254676", "287922", "162583", "399871", "520489"]
    assert [tf.hotp(RFC_SECRET, i) for i in range(10)] == expected


def test_one_step_of_drift_is_accepted_and_a_used_step_never_again():
    secret = tf.new_secret()
    now = 1_800_000_000.0
    step = tf.step_of(now)
    for delta in (-1, 0, 1):
        assert tf.match_totp(secret, tf.hotp(secret, step + delta), now, None) == step + delta
    assert tf.match_totp(secret, tf.hotp(secret, step + 2), now, None) is None
    assert tf.match_totp(secret, tf.hotp(secret, step - 2), now, None) is None
    code = tf.totp(secret, now)
    assert tf.match_totp(secret, code, now, last_step=step) is None  # replay
    assert tf.match_totp(secret, code[:3] + " " + code[3:], now, None) == step  # typed with a blank
    assert tf.match_totp(secret, "12345", now, None) is None and tf.match_totp(secret, "abcdef", now, None) is None


def test_secret_is_encrypted_at_rest_and_unreadable_with_another_key(monkeypatch):
    configure_encryption_key("first-key")
    stored = tf.encrypt_secret("JBSWY3DPEHPK3PXP")
    assert "JBSWY3DPEHPK3PXP" not in stored and tf.decrypt_secret(stored) == "JBSWY3DPEHPK3PXP"
    configure_encryption_key("second-key")
    assert tf.decrypt_secret(stored) is None
    assert tf.decrypt_secret(None) is None
    configure_encryption_key(None)


def test_recovery_codes_are_hashed_and_work_once():
    codes = tf.new_recovery_codes()
    assert len(codes) == 10 and len(set(codes)) == 10 and all(len(c) == 9 and c[4] == "-" for c in codes)
    stored = [tf.hash_recovery_code("u1", c) for c in codes]
    assert not any(c in "".join(stored) for c in codes)
    left = tf.use_recovery_code("u1", codes[3].lower().replace("-", " "), stored)
    assert left is not None and len(left) == 9
    assert tf.use_recovery_code("u1", codes[3], left) is None  # used
    assert tf.use_recovery_code("u2", codes[4], left) is None  # another account
    assert tf.looks_like_recovery_code(codes[0]) and not tf.looks_like_recovery_code("123456")


def test_otpauth_uri_carries_issuer_account_and_secret():
    uri = tf.otpauth_uri("JBSWY3DPEHPK3PXP", "bob@example.com")
    assert uri.startswith("otpauth://totp/PAI%3Abob%40example.com?")
    assert "secret=JBSWY3DPEHPK3PXP" in uri and "issuer=PAI" in uri and "period=30" in uri and "digits=6" in uri


def test_the_setup_link_is_drawn_as_a_qr_picture_here_and_not_by_an_outside_service():
    import segno

    uri = tf.otpauth_uri("JBSWY3DPEHPK3PXP", "bob@example.com")
    picture = tf.qr_image(uri)
    assert picture.startswith("data:image/svg+xml") and "%3Csvg" in picture
    assert "http" not in picture.split("xmlns", 1)[-1].split("%3E", 1)[-1]  # no outside image or link inside the SVG
    # The picture is exactly the QR code of the link (same matrix segno makes for it), small enough to scan.
    assert picture == segno.make(uri, error="m").svg_data_uri(scale=1, border=4, dark="#000", light="#fff")
    assert segno.make(uri, error="m").version <= 10
    assert tf.qr_image(tf.otpauth_uri("JBSWY3DPEHPK3PXQ", "bob@example.com")) != picture


def test_a_challenge_is_never_a_login_token():
    token = tf.create_challenge_token("u1")
    assert tf.decode_challenge_token(token)[0] == "u1"
    assert decode_access_token(token) is None
    old = tf.create_challenge_token("u1", now=datetime.now(UTC) - timedelta(minutes=6))
    assert tf.decode_challenge_token(old) is None


# ---- the real app ------------------------------------------------------------------------------------------------

PASSWORD = "correct-horse-1"


def bearer(token):
    return {"Authorization": "Bearer " + token}


def signup(client, email):
    r = client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD})
    assert r.status_code in (200, 201), r.text
    return r.json()["access_token"], r.json()["user_id"]


def login(client, email, password=PASSWORD):
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


class Clock:
    def __init__(self) -> None:
        self.now = 1_900_000_000.0

    def __call__(self) -> float:
        return self.now

    def tick(self) -> None:
        self.now += tf.STEP_SECONDS


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("twofactor")))
    with TestClient(app) as client:
        clock = Clock()
        app.state.context.two_factor = tf.TwoFactorState(wall_clock=clock)
        admin_token, admin_id = signup(client, "root@example.com")  # the first account is the admin
        yield client, app, clock, bearer(admin_token), admin_id


def enable(client, clock, headers):
    setup = client.post("/api/v1/account/two-factor/setup", json={"password": PASSWORD}, headers=headers)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"].replace(" ", "")
    done = client.post("/api/v1/account/two-factor/confirm", json={"code": tf.totp(secret, clock.now)}, headers=headers)
    assert done.status_code == 200, done.text
    clock.tick()
    return secret, done.json()["recovery_codes"]


def second_step(client, challenge, code):
    return client.post("/api/v1/auth/login/two-factor", json={"challenge_token": challenge, "code": code})


async def _row(app, user_id):
    async with app.state.context.database.session() as session:
        return (await session.execute(select(UserModel).where(UserModel.id == user_id))).scalar_one()


def test_setup_needs_the_password_and_a_first_code(world):
    client, app, clock, _admin, _aid = world
    token, uid = signup(client, "set@example.com")
    h = bearer(token)
    assert client.get("/api/v1/account/two-factor", headers=h).json()["enabled"] is False
    wrong = client.post("/api/v1/account/two-factor/setup", json={"password": "nope-nope-1"}, headers=h)
    assert wrong.status_code == 403 and wrong.json()["detail"] == "wrong_password"
    no_setup = client.post("/api/v1/account/two-factor/confirm", json={"code": "123456"}, headers=h)
    assert no_setup.status_code == 409 and no_setup.json()["detail"] == "two_factor_setup_not_started"

    setup = client.post("/api/v1/account/two-factor/setup", json={"password": PASSWORD}, headers=h).json()
    secret = setup["secret"].replace(" ", "")
    assert setup["otpauth_uri"].startswith("otpauth://totp/") and setup["account"] == "set@example.com"
    assert setup["qr_image"] == tf.qr_image(setup["otpauth_uri"])  # the web Settings page shows it as a picture
    assert client.get("/api/v1/account/two-factor", headers=h).json()["setup_pending"] is True
    bad = client.post("/api/v1/account/two-factor/confirm", json={"code": "000000"}, headers=h)
    assert bad.status_code == 400 and bad.json()["detail"] == "invalid_code"
    ok = client.post("/api/v1/account/two-factor/confirm", json={"code": tf.totp(secret, clock.now)}, headers=h)
    assert ok.status_code == 200 and len(ok.json()["recovery_codes"]) == 10
    status = client.get("/api/v1/account/two-factor", headers=h).json()
    assert status["enabled"] is True and status["recovery_codes_left"] == 10 and "secret" not in status
    again = client.post("/api/v1/account/two-factor/setup", json={"password": PASSWORD}, headers=h)
    assert again.status_code == 409  # the secret is never shown again
    clock.tick()

    import asyncio

    row = asyncio.run(_row(app, uid))
    assert secret not in (row.two_factor_secret or "") and row.two_factor_secret  # encrypted at rest
    assert not any(c in "".join(row.two_factor_recovery) for c in ok.json()["recovery_codes"])
    audited = [
        e
        for e in app.state.context.orchestrator.security_manager.audit_logger.repository.query(limit=10_000)
        if e.user_id == uid
    ]
    assert any(e.event_type == AuditEventType.TWO_FACTOR_ENABLED for e in audited)


def test_sign_in_asks_for_a_code_and_never_hands_out_a_token_on_the_password_alone(world):
    client, _app, clock, _admin, _aid = world
    token, _uid = signup(client, "signin@example.com")
    secret, recovery = enable(client, clock, bearer(token))

    first = login(client, "signin@example.com")
    body = first.json()
    assert first.status_code == 200 and body["two_factor_required"] is True and "access_token" not in body
    assert body["methods"] == ["totp", "recovery"] and body["expires_in"] == 300
    assert "access_token" not in first.cookies
    challenge = body["challenge_token"]
    assert client.get("/api/v1/auth/me", headers=bearer(challenge)).status_code == 401  # not a login token

    code = tf.totp(secret, clock.now)
    done = second_step(client, challenge, code)
    assert done.status_code == 200, done.text
    assert client.get("/api/v1/auth/me", headers=bearer(done.json()["access_token"])).status_code == 200
    replay = second_step(client, login(client, "signin@example.com").json()["challenge_token"], code)
    assert replay.status_code == 401 and replay.json()["detail"] == "invalid_code"  # a code works once

    with_recovery = second_step(client, login(client, "signin@example.com").json()["challenge_token"], recovery[0])
    assert with_recovery.status_code == 200
    reused = second_step(client, login(client, "signin@example.com").json()["challenge_token"], recovery[0])
    assert reused.status_code == 401


def test_five_wrong_codes_lock_the_account_code_step(world):
    client, app, clock, _admin, _aid = world
    token, _uid = signup(client, "lock@example.com")
    secret, _codes = enable(client, clock, bearer(token))
    challenge = login(client, "lock@example.com").json()["challenge_token"]
    answers = [second_step(client, challenge, "000000").status_code for _ in range(5)]
    assert answers == [401, 401, 401, 401, 429]
    right = second_step(client, challenge, tf.totp(secret, clock.now))
    assert right.status_code == 429 and right.json()["detail"] == "too_many_attempts"
    app.state.context.two_factor.attempts.succeeded(_uid)


def test_a_forged_expired_or_stale_challenge_is_refused(world):
    client, _app, clock, _admin_h, _aid = world
    token, uid = signup(client, "stale@example.com")
    secret, _codes = enable(client, clock, bearer(token))
    old = tf.create_challenge_token(uid, now=datetime.now(UTC) - timedelta(minutes=6))
    assert second_step(client, old, tf.totp(secret, clock.now)).json()["detail"] == "challenge_expired"
    assert second_step(client, "not-a-token", "123456").status_code == 401
    assert second_step(client, token, "123456").status_code == 401  # a login token is not a challenge


def test_turning_off_needs_the_password_and_a_code(world):
    client, _app, clock, _admin, _aid = world
    token, _uid = signup(client, "off@example.com")
    h = bearer(token)
    secret, _codes = enable(client, clock, h)
    no_pw = client.post(
        "/api/v1/account/two-factor/disable",
        json={"password": "wrong-pass-1", "code": tf.totp(secret, clock.now)},
        headers=h,
    )
    assert no_pw.status_code == 403
    no_code = client.post(
        "/api/v1/account/two-factor/disable", json={"password": PASSWORD, "code": "000000"}, headers=h
    )
    assert no_code.status_code == 400
    off = client.post(
        "/api/v1/account/two-factor/disable", json={"password": PASSWORD, "code": tf.totp(secret, clock.now)}, headers=h
    )
    assert off.status_code == 200 and off.json()["enabled"] is False
    assert "access_token" in login(client, "off@example.com").json()


def test_new_recovery_codes_replace_the_old_ones(world):
    client, _app, clock, _admin, _aid = world
    token, _uid = signup(client, "codes@example.com")
    h = bearer(token)
    secret, old_codes = enable(client, clock, h)
    fresh = client.post(
        "/api/v1/account/two-factor/recovery-codes",
        json={"password": PASSWORD, "code": tf.totp(secret, clock.now)},
        headers=h,
    )
    assert fresh.status_code == 200 and set(fresh.json()["recovery_codes"]).isdisjoint(old_codes)
    challenge = login(client, "codes@example.com").json()["challenge_token"]
    assert second_step(client, challenge, old_codes[0]).status_code == 401
    assert second_step(client, challenge, fresh.json()["recovery_codes"][0]).status_code == 200


def test_admin_reset_turns_it_off_ends_sessions_and_is_audited(world):
    client, app, clock, admin_h, admin_id = world
    token, uid = signup(client, "lost@example.com")
    enable(client, clock, bearer(token))
    other, _ = signup(client, "notadmin@example.com")
    assert client.post(f"/api/v1/system/users/{uid}/two-factor/reset", headers=bearer(other)).status_code == 403
    users = client.get("/api/v1/system/users", headers=admin_h).json()
    rows = users if isinstance(users, list) else users.get("users", [])
    assert any(u["id"] == uid and u["two_factor"] is True for u in rows)

    import time

    time.sleep(1.1)  # tokens carry whole seconds
    assert client.post(f"/api/v1/system/users/{uid}/two-factor/reset", headers=admin_h).status_code == 204
    assert client.get("/api/v1/auth/me", headers=bearer(token)).status_code == 401
    assert "access_token" in login(client, "lost@example.com").json()
    audit = app.state.context.orchestrator.security_manager.audit_logger.repository.query(limit=10_000)
    assert any(e.event_type == AuditEventType.TWO_FACTOR_RESET and e.user_id == admin_id for e in audit)


def test_admins_can_be_required_to_use_it(world):
    client, app, clock, admin_h, _aid = world
    settings = app.state.context.running_settings
    settings.setdefault("security", {}).setdefault("authentication", {})["require_two_factor_for_admins"] = True
    try:
        refused = client.get("/api/v1/system/users", headers=admin_h)
        assert refused.status_code == 403 and refused.json()["detail"] == "two_factor_setup_required"
        assert login(client, "root@example.com").json()["two_factor_setup_required"] is True
        assert client.get("/api/v1/account/two-factor", headers=admin_h).json()["required"] is True
        secret, _codes = enable(client, clock, admin_h)  # account routes stay open so the admin can set it up
        assert client.get("/api/v1/system/users", headers=admin_h).status_code == 200
        blocked = client.post(
            "/api/v1/account/two-factor/disable",
            json={"password": PASSWORD, "code": tf.totp(secret, clock.now)},
            headers=admin_h,
        )
        assert blocked.status_code == 403 and blocked.json()["detail"] == "two_factor_required_for_admins"
    finally:
        settings["security"]["authentication"]["require_two_factor_for_admins"] = False


# ---- ISS-0443: the wrong-code back-off is kept on the account ------------------------------------------------


def test_the_sign_in_back_off_doubles_up_to_a_day_and_a_right_code_clears_it():
    class Row:
        two_factor_failures = None
        two_factor_locked_until = None

    row, now = Row(), 1_000.0
    locks = [tf.record_wrong_sign_in_code(row, now) for _ in range(15)]
    assert locks[:4] == [0, 0, 0, 0] and locks[4] == tf.BASE_LOCK_SECONDS
    assert locks[9] == 2 * tf.BASE_LOCK_SECONDS and locks[14] == 4 * tf.BASE_LOCK_SECONDS
    assert tf.sign_in_locked_for(row, now) == 4 * tf.BASE_LOCK_SECONDS
    row.two_factor_failures = 500
    assert tf.record_wrong_sign_in_code(row, now) == 0
    for _ in range(4):
        tf.record_wrong_sign_in_code(row, now)
    assert tf.sign_in_locked_for(row, now) == tf.MAX_LOCK_SECONDS
    tf.clear_sign_in_failures(row)
    assert row.two_factor_failures == 0 and tf.sign_in_locked_for(row, now) == 0


def test_the_lock_survives_a_restart_ends_with_its_time_and_is_audited(world):
    import asyncio

    client, app, clock, _admin, _aid = world
    token, uid = signup(client, "backoff@example.com")
    secret, _codes = enable(client, clock, bearer(token))
    challenge = login(client, "backoff@example.com").json()["challenge_token"]
    answers = [second_step(client, challenge, "000000").status_code for _ in range(5)]
    assert answers == [401, 401, 401, 401, 429]
    # A restart forgets the in-memory counter; the account's own lock still holds.
    app.state.context.two_factor.attempts.succeeded(uid)
    held = second_step(client, challenge, tf.totp(secret, clock.now))
    assert held.status_code == 429 and held.json()["detail"] == "too_many_attempts"
    row = asyncio.run(_row(app, uid))
    assert row.two_factor_failures == 5 and row.two_factor_locked_until == int(clock.now) + tf.BASE_LOCK_SECONDS
    events = app.state.context.orchestrator.security_manager.audit_logger.repository.query(limit=10_000)
    assert any(e.event_type == AuditEventType.TWO_FACTOR_LOCKED and e.user_id == uid for e in events)

    clock.now += tf.BASE_LOCK_SECONDS + tf.STEP_SECONDS
    challenge = login(client, "backoff@example.com").json()["challenge_token"]
    ok = second_step(client, challenge, tf.totp(secret, clock.now))
    assert ok.status_code == 200, ok.text
    row = asyncio.run(_row(app, uid))
    assert row.two_factor_failures == 0 and row.two_factor_locked_until is None
    clock.tick()
