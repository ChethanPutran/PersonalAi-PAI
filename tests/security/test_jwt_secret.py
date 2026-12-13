"""Login tokens are signed with SECURITY__JWT_SECRET, never with a default that is public in the source."""

import jwt
import pytest

from pai.security.tokens import auth

GOOD = "0123456789abcdef0123456789abcdef0123456789abcdef"  # 48 chars
OTHER = "fedcba9876543210fedcba9876543210fedcba9876543210"


@pytest.fixture(autouse=True)
def _fresh_secret(monkeypatch):
    """Every test starts with no configured secret and no environment value; the module state is restored."""
    monkeypatch.setattr(auth, "_jwt_secret", None)
    monkeypatch.delenv("SECURITY__JWT_SECRET", raising=False)
    monkeypatch.delenv("PAI_JWT_SECRET", raising=False)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "",
        "   ",
        "change-me-in-production",
        "replace-me",
        "CHANGEME",
        "validate-only-placeholder",
        "test",
        "short-but-not-a-placeholder",
        "x" * 31,
    ],
)
def test_unusable_secrets_are_refused(bad):
    with pytest.raises(ValueError, match="SECURITY__JWT_SECRET"):
        auth.configure_jwt_secret(bad)


def test_a_refused_secret_leaves_nothing_configured():
    with pytest.raises(ValueError):
        auth.configure_jwt_secret("change-me-in-production")
    with pytest.raises(ValueError):
        auth.create_access_token("u1")  # still no default to fall back on


def test_there_is_no_default_secret_without_configuration():
    with pytest.raises(ValueError, match="not set"):
        auth.create_access_token("u1")


def test_the_environment_variable_is_used_when_the_server_did_not_configure_one(monkeypatch):
    monkeypatch.setenv("SECURITY__JWT_SECRET", GOOD)
    token = auth.create_access_token("u1")
    assert jwt.decode(token, GOOD, algorithms=["HS256"])["sub"] == "u1"


def test_the_legacy_variable_is_ignored(monkeypatch):
    monkeypatch.setenv("PAI_JWT_SECRET", GOOD)  # the old name must not silently keep working
    with pytest.raises(ValueError, match="not set"):
        auth.create_access_token("u1")


def test_tokens_are_signed_with_the_configured_secret_and_round_trip():
    auth.configure_jwt_secret(GOOD)
    token = auth.create_access_token("user-42")
    assert jwt.decode(token, GOOD, algorithms=["HS256"])["sub"] == "user-42"
    assert auth.decode_access_token(token) == "user-42"


def test_the_old_public_default_cannot_forge_a_login():
    auth.configure_jwt_secret(GOOD)
    forged = jwt.encode({"sub": "admin", "exp": 4102444800}, "change-me-in-production", algorithm="HS256")
    assert auth.decode_access_token(forged) is None


def test_a_token_from_another_secret_is_rejected_and_reconfiguring_switches_the_key():
    auth.configure_jwt_secret(GOOD)
    token = auth.create_access_token("u1")
    auth.configure_jwt_secret(OTHER)
    assert auth.decode_access_token(token) is None  # signed with the previous secret
    assert auth.decode_access_token(auth.create_access_token("u1")) == "u1"


def test_surrounding_whitespace_in_the_env_file_value_is_ignored():
    auth.configure_jwt_secret(f"  {GOOD}\n")
    assert jwt.decode(auth.create_access_token("u1"), GOOD, algorithms=["HS256"])["sub"] == "u1"
