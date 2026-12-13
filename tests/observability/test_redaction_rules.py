"""What traces hide: secrets by key name (also nested and suffixed), by shape inside text, and nothing that is only a number."""

from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import pytest

from pai.observability.redact import redact, redact_text
from pai.orchestration.state_snapshot import capture_state_snapshot


def test_keys_are_hidden_by_name_suffix_and_nested_value():
    out = redact(
        {
            "db_password": "p",
            "X-Api-Key": "k",
            "Set-Cookie": "a=b",
            "session_cookie": "c",
            "refresh_token": "r",
            "credentials": {"user": "u", "pass": "p"},
            "passphrase": "x",
            "tokens_note": "kept",
            "headers": {"Authorization": "Bearer abcdefghijklmnopqrstu"},
        }
    )
    assert out["db_password"] == out["X-Api-Key"] == out["Set-Cookie"] == out["session_cookie"] == "***"
    assert out["refresh_token"] == out["credentials"] == out["passphrase"] == "***"
    assert out["headers"]["Authorization"] == "***" and out["tokens_note"] == "kept"


def test_counts_and_flags_that_only_look_like_secrets_stay_readable():
    value = {"max_tokens": 800, "prompt_tokens": 12, "token_count": 3, "pin": 4, "secret": True, "has_password": False}
    assert redact(value) == value


@pytest.mark.parametrize(
    "text,gone",
    [
        ("login failed: password=hunter2 for bob", "hunter2"),
        ('config {"api_key": "abc123def456"} loaded', "abc123def456"),
        ("enrolling with pai_enr_Zm9vYmFyYmF6 now", "Zm9vYmFyYmF6"),
        ("push ghp_abcdefghijklmnopqrstuvwxyz0123 done", "ghp_abcdefghijkl"),
        ("slack xoxb-1234567890-abcdefghij", "xoxb-1234567890"),
        ("aws AKIAABCDEFGHIJKLMNOP here", "AKIAABCDEFGHIJKLMNOP"),
        ("key\n-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----\nafter", "MIIEow"),
    ],
)
def test_secrets_are_hidden_inside_free_text(text, gone):
    out = redact_text(text)
    assert gone not in out and "***" in out


def test_ordinary_text_is_left_alone():
    text = "The password policy page says tokens expire; step 3 of 5 finished in 120 ms."
    assert redact_text(text) == text


async def test_the_state_snapshot_copies_only_named_fields_never_a_credential():
    dm = MagicMock()
    dm.list_devices = AsyncMock(
        return_value=[
            NS(
                id="a",
                name="Phone",
                status="online",
                platform="android",
                app_version="1",
                allow_remote_invoke=True,
                allow_remote_install=False,
                token="device-secret",
                password="pw",
                api_key="k",
                push_token="fcm",
                ip="10.0.0.5",
            )
        ]
    )
    snap = await capture_state_snapshot(device_manager=dm, user_id="u1")
    text = repr(snap)
    for leak in ("device-secret", "pw'", "fcm", "10.0.0.5"):
        assert leak not in text
    assert set(snap["devices"][0]) == {
        "id",
        "name",
        "status",
        "platform",
        "app_version",
        "allow_remote_install",
        "allow_remote_invoke",
    }


def test_a_blob_kept_for_view_complete_is_redacted_even_when_a_caller_skips_the_tracer(tmp_path):
    from pai.observability.store import TraceStore

    store = TraceStore(persist_dir=str(tmp_path))
    ref = store.put_blob("tr1", "long output ... password=hunter2 ... Bearer abcdefghijklmnopqrstuvwx ... end")
    full = store.get_blob("tr1", ref)
    assert "hunter2" not in full and "abcdefghijklmnop" not in full and full.endswith("end")
    assert "hunter2" not in next(tmp_path.rglob("*.txt")).read_text()  # nor on disk


async def test_the_router_decision_record_has_only_ids_ranks_and_reasons(monkeypatch):
    import sys

    from pai.observability.store import TraceStore
    from pai.observability.tracer import Tracer, get_tracer, set_tracer

    sys.path.insert(0, "tests/orchestration")
    from test_router_decision_record import _router

    store = TraceStore(persist_dir=None)
    previous = get_tracer()
    set_tracer(Tracer(store))
    try:
        with get_tracer().start_trace("t", trace_id="tr"):
            await _router(monkeypatch).resolve(capability="files.write", user_id="u1")
    finally:
        set_tracer(previous)
    span = next(e for e in store.get_trace("tr") if e.name == "router.resolve" and e.kind == "span.end")
    decision = span.attributes["decision"]
    assert set(decision) == {"ranked_by", "preferred_device_id", "candidates", "rejected"}
    assert set(decision["candidates"][0]) == {
        "rank",
        "device_id",
        "plugin_id",
        "executor_id",
        "plugin_version",
        "score",
    }
    assert all(set(r) <= {"device", "plugin", "reason"} for r in decision["rejected"])


def test_trace_event_error_text_is_redacted_in_the_store(tmp_path):
    """ISS-0056: an exception message with a secret must not reach the stored trace."""
    import time

    from pai.observability.events import TraceEvent
    from pai.observability.store import TraceStore

    store = TraceStore(persist_dir=str(tmp_path))
    store.append(
        TraceEvent(
            trace_id="t1",
            span_id="s1",
            parent_span_id=None,
            kind="span.end",
            name="x",
            timestamp=time.time(),
            error="HTTPError: 401 key sk-abcdefghijklmnopqrstuv password=hunter2",
        )
    )
    stored = next(iter(store._events["t1"]))
    assert "sk-abcdefghijkl" not in stored.error and "hunter2" not in stored.error
