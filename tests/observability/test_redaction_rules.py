"""What traces hide: secrets by key name (also nested and suffixed), by shape inside text, and nothing that is only a number."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import pytest

from pai.observability.redact import redact, redact_text
from pai.orchestration.state_snapshot import capture_state_snapshot


def test_keys_are_hidden_by_name_suffix_and_nested_value():
    out = redact({"db_password": "p", "X-Api-Key": "k", "Set-Cookie": "a=b", "session_cookie": "c", "refresh_token": "r",
                  "credentials": {"user": "u", "pass": "p"}, "passphrase": "x", "tokens_note": "kept",
                  "headers": {"Authorization": "Bearer abcdefghijklmnopqrstu"}})
    assert out["db_password"] == out["X-Api-Key"] == out["Set-Cookie"] == out["session_cookie"] == "***"
    assert out["refresh_token"] == out["credentials"] == out["passphrase"] == "***"
    assert out["headers"]["Authorization"] == "***" and out["tokens_note"] == "kept"


def test_counts_and_flags_that_only_look_like_secrets_stay_readable():
    value = {"max_tokens": 800, "prompt_tokens": 12, "token_count": 3, "pin": 4, "secret": True, "has_password": False}
    assert redact(value) == value


@pytest.mark.parametrize("text,gone", [
    ("login failed: password=hunter2 for bob", "hunter2"),
    ('config {"api_key": "abc123def456"} loaded', "abc123def456"),
    ("enrolling with pai_enr_Zm9vYmFyYmF6 now", "Zm9vYmFyYmF6"),
    ("push ghp_abcdefghijklmnopqrstuvwxyz0123 done", "ghp_abcdefghijkl"),
    ("slack xoxb-1234567890-abcdefghij", "xoxb-1234567890"),
    ("aws AKIAABCDEFGHIJKLMNOP here", "AKIAABCDEFGHIJKLMNOP"),
    ("key\n-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----\nafter", "MIIEow"),
])
def test_secrets_are_hidden_inside_free_text(text, gone):
    out = redact_text(text)
    assert gone not in out and "***" in out


def test_ordinary_text_is_left_alone():
    text = "The password policy page says tokens expire; step 3 of 5 finished in 120 ms."
    assert redact_text(text) == text


async def test_the_state_snapshot_copies_only_named_fields_never_a_credential():
    dm = MagicMock()
    dm.list_devices = AsyncMock(return_value=[NS(
        id="a", name="Phone", status="online", platform="android", app_version="1", allow_remote_invoke=True,
        allow_remote_install=False, token="device-secret", password="pw", api_key="k", push_token="fcm", ip="10.0.0.5")])
    snap = await capture_state_snapshot(device_manager=dm, user_id="u1")
    text = repr(snap)
    for leak in ("device-secret", "pw'", "fcm", "10.0.0.5"):
        assert leak not in text
    assert set(snap["devices"][0]) == {"id", "name", "status", "platform", "app_version", "allow_remote_install",
                                       "allow_remote_invoke"}
