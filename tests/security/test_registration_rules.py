"""PAI-SEC-016: the pure registration rules and the invite service's clock-dependent parts."""

from datetime import UTC, datetime, timedelta

import pytest

from pai.common.enums.account import AccountStatus, RegistrationMode
from pai.security.registration.models import NewInviteRequest
from pai.security.registration.rules import (
    InviteState,
    RegistrationRefusal,
    generate_invite_code,
    hash_invite_code,
    invite_days_from_settings,
    invite_state,
    mode_from_settings,
    status_without_invite,
)
from pai.security.registration.service import RegistrationRefusedError, RegistrationService
from pai.security.tokens.login_revocation import make_state_of
from pai.storage.models import UserModel


def _settings(**authentication):
    return {"security": {"authentication": authentication}}


@pytest.mark.parametrize(
    ("settings", "mode"),
    [
        (_settings(allow_registration=True, registration_approval=False), RegistrationMode.OPEN),
        (_settings(allow_registration=True, registration_approval=True), RegistrationMode.APPROVAL),
        (_settings(allow_registration=False, registration_approval=True), RegistrationMode.INVITE_ONLY),
        (_settings(), RegistrationMode.OPEN),
        (None, RegistrationMode.OPEN),  # unreadable settings never lock people out
    ],
)
def test_the_mode_follows_the_two_settings(settings, mode):
    assert mode_from_settings(settings) is mode


def test_without_an_invite_the_mode_decides_and_the_first_account_is_always_active():
    assert status_without_invite(RegistrationMode.OPEN, is_first_user=False) is AccountStatus.ACTIVE
    assert status_without_invite(RegistrationMode.APPROVAL, is_first_user=False) is AccountStatus.PENDING
    assert status_without_invite(RegistrationMode.INVITE_ONLY, is_first_user=False) is None
    for mode in RegistrationMode:
        assert status_without_invite(mode, is_first_user=True) is AccountStatus.ACTIVE


def test_invite_codes_are_long_random_and_hashed_ignoring_case_and_dashes():
    codes = {generate_invite_code() for _ in range(50)}
    assert len(codes) == 50
    code = codes.pop()
    assert len(code) == 14 and [len(part) for part in code.split("-")] == [4, 4, 4]
    assert not set(code.replace("-", "")) & set("0O1IL")
    assert hash_invite_code(code) == hash_invite_code(f" {code.replace('-', '').lower()} ")
    assert hash_invite_code(code) != hash_invite_code(generate_invite_code())


def test_invite_days_stay_in_range():
    assert invite_days_from_settings(_settings(invite_code_days=3)) == 3
    assert invite_days_from_settings(_settings(invite_code_days=10_000)) == 90
    assert invite_days_from_settings(None) == 7


def test_a_used_invite_shows_as_used_even_after_it_would_have_expired():
    now = datetime(2026, 12, 23, tzinfo=UTC)
    assert invite_state(expires_at=now + timedelta(days=1), used_at=None, now=now) is InviteState.ACTIVE
    assert invite_state(expires_at=now, used_at=None, now=now) is InviteState.EXPIRED
    assert invite_state(expires_at=now - timedelta(days=1), used_at=now, now=now) is InviteState.USED


async def test_an_expired_invite_is_refused(session_factory):
    issued_at = datetime(2026, 12, 1, tzinfo=UTC)
    async with session_factory() as session:
        issued = await RegistrationService(session, clock=lambda: issued_at).issue_invite(
            NewInviteRequest(days=2), created_by="admin", default_days=7
        )
        await session.commit()
        later = RegistrationService(session, clock=lambda: issued_at + timedelta(days=2, seconds=1))
        with pytest.raises(RegistrationRefusedError) as refused:
            await later.admit(
                mode=RegistrationMode.OPEN, email="a@example.com", invite_code=issued.code, is_first_user=False
            )
        assert refused.value.refusal is RegistrationRefusal.INVALID_INVITE
        in_time = RegistrationService(session, clock=lambda: issued_at + timedelta(days=1))
        admission = await in_time.admit(
            mode=RegistrationMode.INVITE_ONLY, email="a@example.com", invite_code=issued.code, is_first_user=False
        )
        assert admission.status is AccountStatus.ACTIVE and admission.invite is not None


async def test_a_waiting_accounts_token_does_not_count(session_factory):
    async with session_factory() as session:
        session.add(UserModel(id="u1", email="w@example.com", hashed_password="x", status=AccountStatus.PENDING.value))
        session.add(UserModel(id="u2", email="a@example.com", hashed_password="x"))
        await session.commit()
    state_of = make_state_of(session_factory)
    assert (await state_of("u1"))[0] is False
    assert (await state_of("u2"))[0] is True
